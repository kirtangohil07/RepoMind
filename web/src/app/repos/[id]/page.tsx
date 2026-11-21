import { Suspense } from 'react';
import WorkspaceScreen from '@/components/screens/WorkspaceScreen';

export default function RepositoryPage() {
  // The workspace reads ?file= / ?start= / ?end= deep links via useSearchParams, which needs a Suspense boundary.
  return (
    <Suspense fallback={<p className="help" style={{ padding: 24 }}>Loading…</p>}>
      <WorkspaceScreen />
    </Suspense>
  );
}
