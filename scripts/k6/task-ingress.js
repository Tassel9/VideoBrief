import http from 'k6/http';
import { check } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';

const acceptedLatency = new Trend('accepted_latency', true);
const unexpected = new Rate('unexpected_error');
const accepted = new Counter('accepted_requests');
const rejected = new Counter('admission_rejections');
const mode = __ENV.MODE || 'shadow';
const rate = Number(__ENV.RATE || 50);
const duration = __ENV.DURATION || '10m';

const scenarios = mode === 'enforced'
  ? {
      ingress_burst: {
        executor: 'per-vu-iterations', vus: 100, iterations: 1, maxDuration: '1m'
      }
    }
  : {
      ingress: {
        executor: 'constant-arrival-rate', rate, timeUnit: '1s', duration,
        preAllocatedVUs: 100, maxVUs: 100
      }
    };

export const options = {
  scenarios,
  thresholds: {
    accepted_latency: ['p(95)<=300'],
    unexpected_error: ['rate<0.01']
  }
};

export default function () {
  const force = (__ENV.FORCE || 'false') === 'true';
  const key = force ? `k6-${mode}-${__VU}-${__ITER}-${Date.now()}` : undefined;
  const response = http.post(
    `${__ENV.BASE_URL}/api/videos/${__ENV.VIDEO_ID}/analyses`,
    JSON.stringify({ force }),
    { headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${__ENV.TOKEN}`,
      ...(key ? { 'Idempotency-Key': key } : {})
    }}
  );
  const expected = response.status === 202 ||
    (mode === 'enforced' && [409, 429, 503].includes(response.status));
  unexpected.add(!expected);
  if (response.status === 202) {
    accepted.add(1);
    acceptedLatency.add(response.timings.duration);
  } else if ([409, 429, 503].includes(response.status)) {
    rejected.add(1);
    check(response, {
      'rejection has integer Retry-After': r => /^\d+$/.test(r.headers['Retry-After'] || ''),
      'rejection has stable reason': r => Boolean(r.json('data.reason'))
    });
  }
}
