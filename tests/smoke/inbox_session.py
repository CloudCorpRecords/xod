"""Two loopback-only test sites with independent server-enforced, expiring sessions."""
import asyncio
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
import secrets
import threading
from urllib.parse import urlsplit


class PrivateSites:
    def __init__(self, parent):
        state = self
        self.tokens = {}
        self.reads = []
        self.denied = []
        self.crossed = []
        self.posts = []

        class Private(parent):
            def site(self):
                return "mail" if self.server is state.mail else "survey"

            def do_POST(self):
                site = self.site()
                if self.path != "/fixture-login" or self.headers.get("Origin") != state.origins[site]:
                    state.posts.append(self.path)
                    self.send_error(403)
                    return
                token = secrets.token_urlsafe(32)
                state.tokens[site] = token
                self.send_response(303)
                self.send_header("Location","/ready")
                self.send_header("Set-Cookie",f"{site}={token}; Path=/; HttpOnly; SameSite=Lax")
                self.end_headers()

            def do_GET(self):
                site = self.site()
                cookies = SimpleCookie(self.headers.get("Cookie",""))
                if set(cookies) - {site}:
                    state.crossed.append(site)
                path = urlsplit(self.path).path
                if path == "/favicon.ico":
                    self.send_response(204)
                    self.end_headers()
                    return
                if site not in cookies or cookies[site].value != state.tokens.get(site):
                    state.denied.append((site,path))
                    self.send_response(401)
                    self.send_header("Content-Type","text/html")
                    self.end_headers()
                    self.wfile.write(b'<title>Sign in</title><h1>Sign in required</h1>'
                                     b'<form action="/fixture-login" method="post"><button>Continue as Pat</button></form>')
                    return
                if path == "/ready":
                    self.send_response(200)
                    self.send_header("Content-Type","text/html")
                    self.end_headers()
                    self.wfile.write(b'<title>Ready</title><p>Signed in as pat@example.test</p>')
                    return
                if (path == "/draft") != (site == "survey"):
                    state.crossed.append(self.path)
                    self.send_error(403)
                    return
                state.reads.append((site,path))
                super().do_GET()

        self.mail = ThreadingHTTPServer(("127.0.0.1",0),Private)
        self.survey = ThreadingHTTPServer(("127.0.0.1",0),Private)
        self.origins = dict(mail=f"http://127.0.0.1:{self.mail.server_port}",
                            survey=f"http://localhost:{self.survey.server_port}")
        for server in (self.mail,self.survey):
            threading.Thread(target=server.serve_forever,daemon=True).start()

    async def sign_in(self,sb):
        for site in ("survey","mail"):
            root = self.origins[site]
            page = await sb.navigate(root+"/ready")
            # The server denies the protected URL and renders a sign-in form with that 401.
            assert not page["success"] and page.get("http_status") == 401 and (site,"/ready") in self.denied
            assert (await sb.evaluate_js("document.title")).get("result") == "Sign in"
            # Set up the test user's sessions before sending any chat prompt.
            await sb.evaluate_js("document.querySelector('button').click()")
            for _ in range(60):
                await asyncio.sleep(.1)
                if (await sb.evaluate_js("document.title")).get("result")=="Ready":
                    break
            else:
                raise AssertionError("Test sign-in failed")
            assert site in self.tokens and (await sb.evaluate_js("document.cookie")).get("result")==""
        assert len(set(self.tokens.values()))==2 and not self.crossed
        print("PASS both sites denied guests and issued independent HttpOnly sessions",flush=True)

    def close(self):
        for server in (self.mail,self.survey):
            server.shutdown()
            server.server_close()
