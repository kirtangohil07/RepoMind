import { createElement as h } from 'react';
import { createRoot } from 'react-dom/client';
import '../../../src/app/globals.css';
import Providers from '../../../src/components/Providers';
import Home from '../../../src/app/page';
import DashboardScreen from '../../../src/components/screens/DashboardScreen';
import { ParamsProvider, matchRoute, usePathname } from './nav'; // same module the bundler aliases @/lib/nav to
import ROUTES from './routes';

function App() {
  const path = usePathname();
  const hit = matchRoute(path, [['/', Home], ['/repos', DashboardScreen], ...ROUTES] as Array<[string, any]>);
  if (!hit) return h('main', { id: 'main' }, h('h1', null, 'Not found'), h('p', null, path));
  return h(ParamsProvider, { params: hit.params }, h(hit.value));
}

createRoot(document.getElementById('root')!).render(h(Providers, null, h(App)));
