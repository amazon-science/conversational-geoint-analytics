export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

/** Health check page for load balancer probes. */
export default function HealthPage() {
  return (
    <div style={{ padding: '20px', fontFamily: 'monospace' }}>
      <h1>Health Check</h1>
      <p>Status: OK</p>
      <p>Time: {new Date().toISOString()}</p>
    </div>
  );
}
