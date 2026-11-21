'use client';
import { Link, usePathname } from '@/lib/nav';
import { Icon } from './ui';
import ThemeToggle from './ThemeToggle';
import { UserMenu } from './Auth';

export default function AppHeader() {
  const path = usePathname() || '/';
  const cur = (p: string, exact = false) => ((exact ? path === p : path === p || path.startsWith(p + '/')) ? 'page' : undefined);
  return (
    <header className="app-header">
      <Link href="/" className="brand" aria-label="RepoMind home">
        <span className="brand-mark"><Icon name="logo" /></span><span className="brand-text">RepoMind</span>
      </Link>
      <nav className="nav" aria-label="Main">
        <Link href="/repos" aria-current={cur('/repos')}>Repositories</Link>
        <Link href="/reviews" aria-current={cur('/reviews')}>Code reviews</Link>
      </nav>
      <span className="spacer" />
      <Link href="/#analyze" className="btn btn-sm btn-primary" aria-label="Analyze a repository"><Icon name="plus" /><span className="hide-sm">Analyze a repository</span></Link>
      <ThemeToggle />
      <UserMenu />
    </header>
  );
}
