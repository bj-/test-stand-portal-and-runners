import { useId, useState } from "react";
import { Link } from "react-router-dom";
import { formatDate } from "./common";
import type { InfrastructureAgent } from "./infrastructure-model";
import { AGENT_STATES, agentDisclosureOpen, agentHasProblem, agentProblemKey, agentRunningFor, agentStateLabel, summarizeAgents } from "./infrastructure-agents-model";

export function AgentCard({ agent, admin }: { agent: InfrastructureAgent; admin: boolean }) {
  const status = AGENT_STATES[agent.state];
  const label = agentStateLabel(agent);
  const runningFor = agentRunningFor(agent);
  const jobs = (ids: number[], title: string) => admin && ids.length > 0
    ? <div className="infra-agent-jobs"><span>{title}:</span>{ids.map((id) => <Link key={id} to={`/jobs/${id}`}>#{id}</Link>)}</div> : null;
  return <article className={`infra-agent-card ${agent.state}${agentHasProblem(agent) ? " problem" : ""}`} aria-label={`${agent.name}: ${label}`}>
    <div className="infra-agent-name"><span className="infra-agent-dot" aria-hidden="true" /><strong>{agent.name || agent.id}</strong></div>
    <span className="infra-agent-state"><span aria-hidden="true">{status.icon} </span>{label}</span>
    {runningFor && <span className="infra-agent-counts">Выполняется {runningFor}</span>}
    <span className="infra-agent-counts">В работе: {agent.running_count} · В очереди: {agent.waiting_count}</span>
    {jobs(agent.running_jobs ?? [], "Выполняются")}{jobs(agent.waiting_jobs ?? [], "Ожидают")}
    <span className="sub">Сигнал: {agent.last_seen ? <time dateTime={agent.last_seen}>{formatDate(agent.last_seen)}</time> : "еще не получен"}</span>
    <span className="sub">Версия: {agent.version || "неизвестна"}{agent.started_at && <> · Запущен: <time dateTime={agent.started_at}>{formatDate(agent.started_at)}</time></>}</span>
  </article>;
}

export function InfrastructureAgents({ agents, admin = false, expanded = false, failed = false }: {
  agents?: InfrastructureAgent[]; admin?: boolean; expanded?: boolean; failed?: boolean;
}) {
  const id = useId();
  const [choice, setChoice] = useState<{ problem: string; open: boolean } | null>(null);
  const summary = summarizeAgents(agents ?? []);
  const problem = agentProblemKey(agents ?? []);
  const open = agentDisclosureOpen(problem, expanded, choice);
  if (!agents?.length) return <section className="infra-agents compact" aria-label="Агенты и раннеры">
    <strong>Агенты и раннеры</strong><span className="sub">{agents ? "Агенты не подключены" : "Данные об агентах недоступны"}</span>
  </section>;
  return <section className={`infra-agents${problem ? " has-problem" : ""}`} aria-label="Агенты и раннеры">
    <button type="button" className="infra-agents-toggle" aria-expanded={open} aria-controls={id} onClick={() => setChoice({ problem, open: !open })}>
      <span aria-hidden="true">{open ? "▾" : "▸"}</span><strong>Агенты и раннеры</strong>
      <span className={`infra-agents-summary${!failed && !problem && summary.available === summary.total ? " online" : ""}`}>На связи {summary.available} из {summary.total}{summary.busy > 0 && ` · заняты ${summary.busy}`}{summary.disabled > 0 && ` · отключены ${summary.disabled}`}{summary.problems.length > 0 && ` · требуют внимания ${summary.problems.length}`}</span>
    </button>
    {summary.problems.length > 0 && <div className="infra-agent-alerts" role="status">{summary.problems.map((agent) => <span key={agent.id}>
      <strong>{agent.name || agent.id}</strong>: {AGENT_STATES[agent.state].label}
      {agent.waiting_count > 0 && <> · в очереди: {agent.waiting_count}{admin && (agent.waiting_jobs ?? []).slice(0, 3).map((job) => <Link key={job} to={`/jobs/${job}`}>#{job}</Link>)}</>}
    </span>)}</div>}
    {open && <div id={id} className="infra-agents-content">
      {failed && <p className="sub" role="status">Не удалось обновить данные агентов. Показан последний полученный сигнал.</p>}
      <div className="infra-agent-grid">{agents.map((agent) => <AgentCard key={agent.id} agent={agent} admin={admin} />)}</div>
    </div>}
  </section>;
}
