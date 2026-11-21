import WorkspaceScreen from '../../../src/components/screens/WorkspaceScreen';
import SetupScreen from '../../../src/components/screens/SetupScreen';
import ArchitectureScreen from '../../../src/components/screens/ArchitectureScreen';

/** Extra screens registered with the browser harness (mirrors the Next.js route tree). */
const ROUTES: Array<[string, any]> = [
  ['/repos/:id', WorkspaceScreen],
  ['/repos/:id/setup', SetupScreen],
  ['/repos/:id/architecture', ArchitectureScreen],
];
export default ROUTES;
