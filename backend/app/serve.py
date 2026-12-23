"""Production entry: the main app plus the RAJI task engine routes."""
import os
from .main import create_app
from .agent import router
from . import ops, reachpage

app = create_app()
app.include_router(router(app.state.eng))
app.include_router(ops.router(app.state.eng))
app.include_router(reachpage.router(app.state.eng))
if os.environ.get("AUTOPILOT_SERVE"):
    app.openapi_url = None
