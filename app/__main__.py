import os

import uvicorn

if __name__ == "__main__":
    # Local default is loopback only; a host sets HOST=0.0.0.0 and PORT.
    uvicorn.run("app.api:create_app", factory=True,
                host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
