import http from 'k6/http';
import { Counter, Rate } from 'k6/metrics';

const unexpected = new Rate('unexpected_error');
const created = new Counter('created_events');
const rejected = new Counter('rejected_events');
const actors = __ENV.ACTORS_FILE ? JSON.parse(open(__ENV.ACTORS_FILE)) : null;

if (actors && (!Array.isArray(actors) || actors.length === 0 ||
    actors.some(actor => !actor.token || !actor.videoId))) {
  throw new Error('ACTORS_FILE must contain a non-empty [{token, videoId}] array');
}

export const options = {
  scenarios: {
    outbox: {
      executor: 'constant-arrival-rate', rate: Number(__ENV.RATE || 50),
      timeUnit: '1s', duration: __ENV.DURATION || '10m',
      preAllocatedVUs: 100, maxVUs: 150
    }
  },
  thresholds: { unexpected_error: ['rate<0.01'] }
};

export default function () {
  const actor = actors ? actors[(__VU + __ITER) % actors.length] : {
    token: __ENV.TOKEN,
    videoId: __ENV.VIDEO_ID
  };
  const key = `outbox-${__VU}-${__ITER}-${Date.now()}`;
  const response = http.post(
    `${__ENV.BASE_URL}/api/videos/${actor.videoId}/analyses`,
    JSON.stringify({ force: true }),
    { headers: {
      'Content-Type': 'application/json', Authorization: `Bearer ${actor.token}`,
      'Idempotency-Key': key
    }}
  );
  unexpected.add(response.status !== 202);
  if (response.status === 202) {
    created.add(1);
  } else {
    rejected.add(1);
  }
}
