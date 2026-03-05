import uvicorn

from mie.api.app import app
from mie.logging import setup_logging
from mie.settings import get_settings

if __name__ == "__main__":
    settings = get_settings()
    setup_logging("api", json_output=settings.log_json)
    uvicorn.run(app, host="0.0.0.0", port=8099)
