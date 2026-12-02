import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { FakeApi } from './adapters/fake-api';
import { HttpApi } from './adapters/http-api';
import { createApp } from './core/app';
import { App } from './ui/App';
import './ui/styles.css';

// Demo mode (in-memory FakeApi, no server): `?demo=1` in the URL or VITE_PANDORA_DEMO=1 at build time.
const query = new URLSearchParams(window.location.search);
const demoParam = query.get('demo');
const demo = demoParam != null ? demoParam !== '0' && demoParam !== 'false' : import.meta.env.VITE_PANDORA_DEMO === '1';

const api = demo
  ? new FakeApi({ processingSpeed: Number(query.get('speed')) || 1 })
  : new HttpApi({ baseUrl: import.meta.env.VITE_PANDORA_API_BASE || '/api/v1' });
const app = createApp(api);
void app.actions.init(query.get('video'));

const root = document.getElementById('root');
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App app={app} demo={demo} />
    </StrictMode>,
  );
}
