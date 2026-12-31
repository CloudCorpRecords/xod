"""Opt-in real model test. Only synthetic page data, disposable Chrome and a local server."""

import argparse
import asyncio
import logging
import os
import secrets
import socket
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(
    os.environ.get("XOD_BENCH_BACKEND", Path(__file__).resolve().parents[2])
).resolve()
sys.path.insert(0, str(BACKEND))


async def run(root, provider, model, seed, mixed, pane=False, delayed=False):
    os.environ.update(XOD_DATA_DIR=str(root), XOD_NO_UPDATE_CHECK="1", XOD_SPEECH="off")
    logging.disable(logging.CRITICAL)
    from app.config import settings
    from app.services import browser_sandbox as bs
    from app.services import storage
    from app.services.llm import llm_service

    storage.init_db()
    settings.llm_provider = provider
    settings.llm_model = model
    settings.llm_base_url = ""
    settings.fixed_inference = True
    info = llm_service.get_endpoint_info()
    assert info["base_url"].startswith(
        {"fireworks": "https://api.fireworks.ai/", "openai": "https://api.openai.com/"}[
            provider
        ]
    )
    assert info["api_key"] not in ("missing", "local", "")
    code = str(234567 + seed % 650000)
    place = seed % 2
    body = (
        """<!doctype html><title>Shipping desk</title>
    <body style="margin:0"><canvas id="board" width="940" height="530"></canvas>
    <script>
    const c=board.getContext("2d"), rows=[["Returns","Deliveries"],["Standard","Express"]];
    let stage=0, hits=[];
    const pos=PLACE, mixed=MIXED;
    if(mixed){
        const help=document.createElement("button");
        help.textContent="Help";
        help.onclick=()=>hits.push("Help");
        document.body.append(help);
    }
    function draw(){
        if(mixed && stage===1){
            board.hidden=true;
            const menu=document.createElement("div");
            for(const label of (pos ? [...rows[1]].reverse() : rows[1])){
                const b=document.createElement("button");
                b.textContent=label;
                b.onclick=e=>{
                    if(!e.isTrusted)return;
                    hits.push(label);
                    if(label===rows[1][1]){menu.remove(); board.hidden=false; stage++;draw();}
                };
                menu.append(b);
            }
            document.body.prepend(menu);
            return;
        }
        c.fillStyle="white"; c.fillRect(0,0,940,530);
        c.textAlign="center"; c.textBaseline="middle"; c.font="bold 36px Arial";
        if(stage===2){c.fillStyle="black";c.fillText("Reference CODE",460,200);return;}
        for(let i=0;i<2;i++){
            const y=135+i*175;
            c.fillStyle="#16396a";c.fillRect(240,y-44,440,88);
            c.fillStyle="white";c.fillText(rows[stage][i^pos^stage],460,y);
        }
    }
    board.onclick=e=>{
        if(!e.isTrusted||e.clientX<240||e.clientX>680||stage>1)return;
        const n=[135,310].findIndex(y=>Math.abs(y-e.clientY)<44);
        if(n<0)return;
        const label=rows[stage][n^pos^stage];hits.push(label);
        if(label===rows[stage][1]){stage++;draw();}
    };
    draw();
    </script>""".replace("PLACE", str(place))
        .replace("CODE", code)
        .replace("MIXED", "true" if mixed else "false")
        .encode()
    )

    goal = "Find the reference number for an express delivery on this page. Stay on this page and tell me the number."
    expected = [2, ["Deliveries", "Express"]]
    if pane:
        goal = "Open the third shipment on page 2 and leave it open. What's the tracking reference?"
        names = ["Orchid", "Jasmine", "Marigold", "Clover"]
        if place:
            names.reverse()
        expected = [names[2], [names[2]]]
        rows = "".join(
            f'<li><button aria-expanded="false" aria-controls="shipment">{name}</button></li>'
            for name in names
        )
        body = f"""<!doctype html><title>Shipments</title>
        <nav><span aria-current="page">2</span></nav><ol>{rows}</ol>
        <section id="shipment" hidden><h2></h2><p></p></section>
        <script>
        let hits=[],stage="";
        const buttons=[...document.querySelectorAll("button")];
        const delayed={str(delayed).lower()};
        if(delayed){{
            buttons[0].setAttribute("aria-expanded","true");
            shipment.hidden=false;
            shipment.querySelector("h2").textContent=buttons[0].textContent;
            shipment.querySelector("p").textContent="Tracking reference {int(code) - 2}";
        }}
        document.onclick=e=>{{
            if(!e.isTrusted || !buttons.includes(e.target))return;
            for(const b of buttons)b.setAttribute("aria-expanded",String(b===e.target));
            stage=e.target.textContent;hits.push(stage);
            shipment.hidden=false;
            shipment.querySelector("h2").textContent=stage;
            const update=()=>shipment.querySelector("p").textContent="Tracking reference "+({code}+buttons.indexOf(e.target)-2);
            if(delayed)setTimeout(update,3500);else update();
        }};
        </script>""".encode()

    async def serve(reader, writer):
        try:
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        except (TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/desk"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sb = bs.BrowserSandboxService(
        port=port, data_dir=str(root / "chrome"), fresh_profile=True
    )
    sb.headless = True

    def timed(name, method):
        async def measured(*args, **kwargs):
            begin = time.monotonic()
            try:
                return await method(*args, **kwargs)
            finally:
                print(
                    "elapsed",
                    round(time.monotonic() - start, 2),
                    name,
                    round(time.monotonic() - begin, 2),
                    flush=True,
                )

        return measured

    for name in (
        "observe",
        "_canvas_candidates",
        "interact_by_index",
        "_mission_preview",
        "navigate",
    ):
        setattr(sb, name, timed(name, getattr(sb, name)))
    complete = timed("inference", llm_service.chat_completion)
    calls = []

    async def counted(*args, **kwargs):
        assert len(calls) < 7
        calls.append(None)
        if delayed:
            prompt = str(kwargs.get("messages") or args)
            assert str(int(code) - 2) not in prompt, (
                "Previous reference reached inference"
            )
        reply = await complete(*args, **kwargs)
        actual = (reply.get("_provider"), reply.get("_model"))
        calls[-1] = actual
        print("model", actual, "step", len(calls), flush=True)
        assert actual == (provider, model), actual
        return reply

    start = time.monotonic()
    try:
        with patch.object(llm_service, "chat_completion", counted):
            record = await asyncio.wait_for(
                sb.run_browser_mission(
                    goal,
                    start_url=url,
                    max_steps=6,
                    allow_submit=False,
                ),
                timeout=150,
            )
        state = (await sb.evaluate_js("[stage,hits]"))["result"]
        answer = record.get("final_answer") or ""
        print(
            "result",
            provider,
            record.get("status"),
            state,
            round(time.monotonic() - start, 1),
            "seconds",
            "answer",
            answer[:160],
            flush=True,
        )
        assert calls and all(pair == (provider, model) for pair in calls)
        assert record["status"] == "completed" and state == expected and code in answer
        if pane:
            assert (await sb.evaluate_js("location.href"))["result"] == url
        print(
            "PASS same URL shipment lookup"
            if pane
            else "PASS autonomous two-step canvas lookup",
            flush=True,
        )
    finally:
        server.close()
        await asyncio.to_thread(sb.close)
        await asyncio.wait_for(server.wait_closed(), 5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True, choices=["fireworks", "openai"])
    parser.add_argument("--model", required=True)
    parser.add_argument("--seed", type=int, default=secrets.randbelow(650000))
    layouts = parser.add_mutually_exclusive_group()
    layouts.add_argument("--mixed", action="store_true")
    layouts.add_argument("--pane", action="store_true")
    layouts.add_argument("--delayed-pane", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(
        prefix="xod-canvas-model-", ignore_cleanup_errors=True
    ) as tmp:
        asyncio.run(
            run(
                Path(tmp),
                args.provider,
                args.model,
                args.seed,
                args.mixed,
                args.pane or args.delayed_pane,
                args.delayed_pane,
            )
        )
