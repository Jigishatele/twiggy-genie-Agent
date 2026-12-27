import logging
import os

import uvicorn
from dotenv import load_dotenv

from .llm import Llm
from .main import create_app


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    port = int(os.environ.get("PORT") or 3000)
    database_url = os.environ.get("DATABASE_URL") or "sqlite:///twiggy.db"
    llm = Llm.from_env()
    app = create_app(
        database_url, llm, port,
        stage_seconds=float(os.environ.get("ORDER_STAGE_SECONDS") or 20),
        secure_cookies=os.environ.get("APP_ENV") == "production",
    )  # fmt: skip
    print(f"Twiggy on http://localhost:{port} | database: {'SQLite' if database_url.startswith('sqlite') else 'Postgres'} | Genie: {llm.model if llm else 'offline planner (set LLM_API_KEY for the LLM)'}", flush=True)
    # One process: live updates and the simulator live in memory. Forwarded headers come from the host's proxy.
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", proxy_headers=True, forwarded_allow_ips="*", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
