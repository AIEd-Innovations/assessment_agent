"""Entry point for Vercel, which serves the `app` defined in a root main.py. Locally, use run.py."""
from assessment_agent.main import create_assessment_app

app = create_assessment_app()
