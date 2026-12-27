"""What only the demo has."""
import asyncio

import httpx
from fastapi import FastAPI

from demo.wake import Wake, add_to


def test_nobody_is_sent_to_the_company_before_it_is_awake():
    async def go():
        answers, asked = [429, 503], []

        async def company(request):
            asked.append(request.url.path)
            return httpx.Response(answers.pop(0) if answers else 200)
        app = FastAPI()
        add_to(app, Wake("http://company.example/well-known", httpx.MockTransport(company), pause=0.01))

        @app.post("/dashboard/api/company/start")
        async def start():
            return {"asked": len(asked)}

        @app.get("/dashboard/api/hello")
        async def hello():
            return {}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://demo") as http:
            assert (await http.get("/dashboard/api/hello")).status_code == 200  # Doesn't wait
            assert (await http.post("/dashboard/api/company/start")).json() == {"asked": 3}
            assert (await http.post("/dashboard/api/company/start")).json() == {"asked": 3}  # Still awake
    asyncio.run(go())
