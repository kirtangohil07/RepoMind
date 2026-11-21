import { Link } from '@/lib/nav';
import AppHeader from '@/components/AppHeader';
import AnalyzeForm from '@/components/AnalyzeForm';
import { Icon, type IconName } from '@/components/ui';

const FEATURES: Array<{ icon: IconName; title: string; text: string }> = [
  { icon: 'github', title: 'Analyze any public GitHub repository', text: 'Paste a URL. RepoMind downloads it safely, detects languages, frameworks and structure, and indexes the code.' },
  { icon: 'layers', title: 'Understand the architecture', text: 'See how frontend, API, services and data layers connect, derived from the real import graph, with file-level evidence.' },
  { icon: 'message', title: 'Chat with your codebase', text: 'Ask how things work. Answers are grounded in retrieved code and cite the exact files and line ranges.' },
  { icon: 'bug', title: 'Debug code', text: 'Select code, ask why an endpoint returns a 500, and get confirmed issues separated from possibilities.' },
  { icon: 'database', title: 'Find dependencies', text: 'See what a project depends on, what it builds with, and where environment variables are used.' },
  { icon: 'folder', title: 'Explore the structure', text: 'Browse and search files, jump to symbols and routes, and ask the AI about a file or a selection.' },
];

export default function Home() {
  return (
    <div className="app">
      <AppHeader />
      <main id="main">
        <section className="hero" aria-labelledby="hero-title">
          <h1 id="hero-title">Chat with any <em>GitHub repository</em></h1>
          <p className="lead">An AI engineer that has read the whole codebase: it explains the architecture, finds where things happen, and helps you debug, with citations to the real code.</p>
          <AnalyzeForm />
          <p className="help" style={{ marginTop: 6 }}>Public repositories only · No GitHub token needed · Repository code is never executed</p>
        </section>

        <div className="container" style={{ paddingTop: 10 }}>
          <h2 className="section-title">What you can do</h2>
          <div className="features">
            {FEATURES.map((f) => (
              <article className="feature" key={f.title}>
                <h3><Icon name={f.icon} />{f.title}</h3>
                <p>{f.text}</p>
              </article>
            ))}
          </div>

          <h2 className="section-title">How it works</h2>
          <div className="steps" role="list">
            <div className="step" role="listitem"><strong>Fetch and analyze</strong><p className="help">Download a snapshot, detect the stack, skip binaries and secrets.</p></div>
            <div className="step" role="listitem"><strong>Parse and chunk</strong><p className="help">Split code by function and class, keeping paths and line numbers.</p></div>
            <div className="step" role="listitem"><strong>Embed and index</strong><p className="help">Build a hybrid semantic and keyword index of the codebase.</p></div>
            <div className="step" role="listitem"><strong>Ask anything</strong><p className="help">Get grounded answers with clickable references.</p></div>
          </div>
          <p style={{ marginTop: 26 }}>Prefer full control? <Link href="/repos">Open your repositories</Link> or use <strong>Try manually</strong> to tune file filters and chunking before indexing.</p>
        </div>
      </main>
      <footer className="footer">RepoMind · Answers are generated from retrieved code. Always verify before relying on them.</footer>
    </div>
  );
}
