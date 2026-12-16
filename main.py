from fastapi import FastAPI

app = FastAPI(title="MeetingPeek AI")


@app.get("/health")
def health() -> dict[str, str]:
    """Check that the API process responds without calling external services."""
    return {"status": "ok"}
