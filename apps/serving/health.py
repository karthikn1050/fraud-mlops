"""
Step 3.5 — Real inference health endpoint.

Makes an actual Triton inference call with a 44-zero input.
Returns HTTP 200 only if Triton responds with a valid probability.
Catches model loading failures, backend crashes, and shape mismatches
that a simple ping would miss.
"""
import os
from fastapi import FastAPI, HTTPException
import httpx

app = FastAPI()

TRITON_URL = os.getenv(
    "TRITON_URL",
    "http://fraud-xgb-cpu-predictor.fraud-serving.svc.cluster.local:8080",
)
FEATURE_COUNT = 44  # 34 transaction + 10 identity features


@app.get("/healthz")
async def health():
    payload = {
        "inputs": [{
            "name":     "input__0",
            "shape":    [1, FEATURE_COUNT],
            "datatype": "FP32",
            "data":     [0.0] * FEATURE_COUNT,
        }]
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.post(
                f"{TRITON_URL}/v2/models/fraud-xgb/infer",
                json=payload,
            )
        r.raise_for_status()
        prediction = r.json()["outputs"][0]["data"][0]
        if not (0.0 <= prediction <= 1.0):
            raise ValueError(f"Prediction out of range: {prediction}")
        return {"status": "ok", "prediction": prediction}
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e))


@app.get("/readyz")
async def ready():
    async with httpx.AsyncClient(timeout=3.0) as client:
        r = await client.get(f"{TRITON_URL}/v2/models/fraud-xgb/ready")
    if r.status_code == 200:
        return {"status": "ready"}
    raise HTTPException(status_code=503, detail="Model not ready")
