import { useState } from 'react';
import { Activity, BarChart3, Bot, LineChart, SlidersHorizontal, BrainCircuit, FileSearch, FlaskConical, LayoutDashboard, TrendingUp, Settings2, ShieldCheck, Sparkles } from 'lucide-react';
import { Shell, type NavItem } from './components/Shell';
import type { SessionUser } from './lib/auth';
import { AdminPage } from './pages/AdminPage';
import { ReinforcementLearningPage } from './pages/ReinforcementLearningPage';
import { LoginPage } from './pages/LoginPage';
import { RegisterPage } from './pages/RegisterPage';
import { OverviewPage } from './pages/OverviewPage';
import { ResearchWorkspacePage } from './pages/ResearchWorkspacePage';
import { ExperimentLabPage } from './pages/ExperimentLabPage';
import { StrategyBacktestPage } from './pages/StrategyBacktestPage';
import { ResearchIntelligencePage } from './pages/ResearchIntelligencePage';
import { ModelGovernancePage } from './pages/ModelGovernancePage';
import { PaperExecutionPage } from './pages/PaperExecutionPage';
import { FeedbackMonitoringPage } from './pages/FeedbackMonitoringPage';
import { AgenticResearchPage } from './pages/AgenticResearchPage';
import { LiveMarketPage } from './pages/LiveMarketPage';
import { AgentControlPage } from './pages/AgentControlPage';

type Page = 'overview' | 'research' | 'intelligence' | 'agentic' | 'market' | 'agents' | 'experiments' | 'backtests' | 'rl' | 'governance' | 'paper' | 'feedback' | 'admin';

const ALL_NAV: NavItem[] = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard, keywords: 'home dashboard' },
  { id: 'research', label: 'Research Workspace', icon: FileSearch, keywords: 'sec edgar filings data csv ohlcv upload' },
  { id: 'intelligence', label: 'Research Intelligence', icon: Sparkles, keywords: 'ai reports documents sentiment citations' },
  { id: 'agentic', label: 'Agentic Research', icon: Bot, keywords: 'agents multi-agent run evidence report review' },
  { id: 'market', label: 'Live Market Data', icon: LineChart, keywords: 'quotes news filings fred macro earnings provider' },
  { id: 'agents', label: 'Agent Control', icon: SlidersHorizontal, keywords: 'autonomy schedules monitoring alerts evaluation prompts registry' },
  { id: 'experiments', label: 'Experiment Lab', icon: FlaskConical, keywords: 'hypothesis features models' },
  { id: 'backtests', label: 'Strategy & Backtest Lab', icon: BarChart3, keywords: 'strategy backtest risk' },
  { id: 'rl', label: 'RL Strategy Lab', icon: BrainCircuit, keywords: 'reinforcement learning ppo sac' },
  { id: 'governance', label: 'Model Governance', icon: ShieldCheck, keywords: 'registry approvals audit' },
  { id: 'paper', label: 'Paper Execution', icon: Activity, keywords: 'orders positions ledger kill switch' },
  { id: 'feedback', label: 'Feedback & Monitoring', icon: TrendingUp, keywords: 'drift predictions outcomes' },
  { id: 'admin', label: 'Operations & Admin', icon: Settings2, keywords: 'users jobs health settings' },
];

export default function App() {
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<SessionUser | null>(null);
  const [page, setPage] = useState<Page>('overview');
  const [authView, setAuthView] = useState<'login' | 'register'>('login');

  const signIn = (nextToken: string, nextUser: SessionUser) => { setToken(nextToken); setUser(nextUser); setPage('overview'); };
  if (!token || !user) {
    return authView === 'login'
      ? <LoginPage onLogin={signIn} onShowRegister={() => setAuthView('register')} />
      : <RegisterPage onLogin={signIn} onShowLogin={() => setAuthView('login')} />;
  }

  const roles = user.roles.map(role => role.key);
  const hasAny = (...keys: string[]) => keys.some(key => roles.includes(key));
  const nav = ALL_NAV.filter(item => {
    if (item.id === 'governance') return hasAny('ADMIN', 'RISK_REVIEWER', 'QUANT_RESEARCHER', 'PORTFOLIO_ANALYST', 'READ_ONLY_VIEWER');
    if (item.id === 'paper') return hasAny('ADMIN', 'PORTFOLIO_ANALYST', 'RISK_REVIEWER', 'READ_ONLY_VIEWER');
    if (item.id === 'admin') return hasAny('ADMIN', 'RISK_REVIEWER', 'PORTFOLIO_ANALYST', 'READ_ONLY_VIEWER');
    return true;
  });
  const signOut = () => { setToken(null); setUser(null); setAuthView('login'); };

  return (
    <Shell token={token} user={user} items={nav} active={page} onNavigate={id => setPage(id as Page)} onSignOut={signOut}>
      {page === 'overview' && <OverviewPage token={token} userName={user.full_name} onNavigate={id => setPage(id as Page)} />}
      {page === 'research' && <ResearchWorkspacePage token={token} onNavigate={id => setPage(id as Page)} />}
      {page === 'intelligence' && <ResearchIntelligencePage token={token} roles={roles} />}
      {page === 'agentic' && <AgenticResearchPage token={token} roles={roles} />}
      {page === 'market' && <LiveMarketPage token={token} />}
      {page === 'agents' && <AgentControlPage token={token} roles={roles} />}
      {page === 'experiments' && <ExperimentLabPage token={token} userId={user.id} roles={roles} />}
      {page === 'backtests' && <StrategyBacktestPage token={token} roles={roles} onNavigate={id => setPage(id as Page)} />}
      {page === 'rl' && <ReinforcementLearningPage token={token} roles={roles} />}
      {page === 'governance' && <ModelGovernancePage token={token} userId={user.id} roles={roles} />}
      {page === 'paper' && <PaperExecutionPage token={token} roles={roles} />}
      {page === 'feedback' && <FeedbackMonitoringPage token={token} roles={roles} />}
      {page === 'admin' && <AdminPage token={token} />}
    </Shell>
  );
}
