import { AlertCircle, LoaderCircle, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import type { StatusTone } from "./lib/admin-format";

export function PageHeader({ title, description, action }: { title: string; description?: string; action?: ReactNode }) {
  return <header className="admin-page-heading"><div><h1>{title}</h1>{description && <span>{description}</span>}</div>{action}</header>;
}

export function StatusPill({ tone, children }: { tone: StatusTone; children: ReactNode }) {
  return <span className={`admin-pill is-${tone}`}>{children}</span>;
}

export function RefreshButton({ loading, onClick }: { loading: boolean; onClick: () => void }) {
  return <button className="admin-refresh" type="button" onClick={onClick} disabled={loading}>{loading ? <LoaderCircle className="admin-spin" size={16} /> : <RefreshCw size={16} />}刷新</button>;
}

export function InitialLoading({ label = "正在加载…" }: { label?: string }) {
  return <div className="admin-loading" role="status"><LoaderCircle className="admin-spin" size={20} />{label}</div>;
}

export function LoadError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return <section className="admin-state"><AlertCircle size={27} /><h2>暂时无法加载</h2><p role="alert">{message}</p><button className="admin-primary-button" type="button" onClick={onRetry}>重新加载</button></section>;
}

export function InlineError({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return <div className="admin-alert" role="alert"><AlertCircle size={17} /><span>{message}</span>{onRetry && <button type="button" onClick={onRetry}>重试</button>}</div>;
}
