"""Entry point kept at the lab path: `python -m app.worker` runs the replicator loop."""
from .pipeline.replicator import run

if __name__ == "__main__":
    run()
