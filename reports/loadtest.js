import http from "k6/http";
import { check } from "k6";

export let options = {
  stages: [
    { duration: "2m", target: 200 },
    { duration: "5m", target: 1000 },
    { duration: "2m", target: 0 },
  ],
  thresholds: {
    http_req_duration: ["p(95)<100"],  // p95 < 100ms SLO
    http_req_failed:   ["rate<0.01"],  // < 1% error rate
  },
};

// 35 features: numeric subset used by the deployed model
// (TransactionAmt, card1-5, addr1-2, dist1, C1-14, D1-15, V12-34, id_01-13)
const FEATURE_COUNT = 35;

const TRITON_URL = __ENV.TRITON_URL ||
  "http://fraud-xgb-cpu-predictor.fraud-serving.svc.cluster.local:8080";

const payload = JSON.stringify({
  instances: [Array(FEATURE_COUNT).fill(0.0)],
});

const headers = { "Content-Type": "application/json" };

export default function () {
  const res = http.post(
    `${TRITON_URL}/v1/models/fraud-xgb-cpu:predict`,
    payload,
    { headers },
  );
  check(res, {
    "status 200":          (r) => r.status === 200,
    "has predictions":     (r) => JSON.parse(r.body).predictions !== undefined,
    "prediction in range": (r) => {
      const body = JSON.parse(r.body);
      if (!body.predictions) return false;
      const prob = body.predictions[0];
      return prob >= 0.0 && prob <= 1.0;
    },
  });
}
