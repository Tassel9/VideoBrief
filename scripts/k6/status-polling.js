import http from 'k6/http';
import { check } from 'k6';
import { Rate } from 'k6/metrics';

const unexpected = new Rate('unexpected_error');

export const options = {
  scenarios: {
    status: {
      executor: 'constant-arrival-rate', rate: Number(__ENV.RATE || 250),
      timeUnit: '1s', duration: __ENV.DURATION || '10m',
      preAllocatedVUs: 100, maxVUs: 200
    }
  },
  thresholds: {
    http_req_duration: ['p(95)<=200'],
    unexpected_error: ['rate<0.01']
  }
};

export default function () {
  const response = http.get(
    `${__ENV.BASE_URL}/api/videos/${__ENV.VIDEO_ID}/analyses/${__ENV.RUN_ID}`,
    { headers: { Authorization: `Bearer ${__ENV.TOKEN}` } }
  );
  const ok = check(response, {
    'status 200': r => r.status === 200,
    'contains parse status': r => Boolean(r.json('data.parseStatus'))
  });
  unexpected.add(!ok);
}
