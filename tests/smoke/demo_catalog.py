"""Disposable public practice shop sign-in for browser tests."""
from app.services.browser_run import run_browser_steps


async def fixture_login(sb):
    # Only the public training fixture can read these advertised demo values.
    values = (await sb.evaluate_js(r"""(() => {
        if (location.href!=='https://www.saucedemo.com/' ||
            document.title!=='Swag Labs' || !document.querySelector('#login-button')) return null;
        const group = document.querySelector('#login_credentials'), info=document.querySelector('.login_password');
        if (!group?.innerText.includes('Accepted usernames') || !info?.innerText.includes('Password for all users')) return null;
        const names=group.innerText.split(/\s+/);
        if (!names.includes('standard_user')) return null;
        return ['standard_user', info.innerText.trim().split(/\s+/).pop()];
    })()""")).get("result")
    assert values and len(values)==2 and all(values)
    for selector,value in zip(("#user-name","#password"),values):
        assert sb.current_url=="https://www.saucedemo.com/"
        assert (await sb.type_text(selector,value)).get("success")
    step = await run_browser_steps(sb,[dict(action="click",target="#login-button",once=True,
                                  expect={"url_contains":"/inventory.html"})],owner="practice",max_recoveries=0)
    assert step["status"]=="completed"
