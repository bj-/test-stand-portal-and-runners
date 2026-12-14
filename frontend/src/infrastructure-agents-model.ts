import type { InfrastructureAgent } from "./infrastructure-model";

export const AGENT_STATES = {
  idle: { label: "Свободен", icon: "✓" }, busy: { label: "Занят", icon: "▶" },
  stale: { label: "Нет свежего сигнала", icon: "!" }, offline: { label: "Нет связи", icon: "✕" },
  disabled: { label: "Отключен", icon: "○" },
} as const;

export function agentStateLabel(agent: InfrastructureAgent) {
  return agent.state === "idle" && ["updater", "docker-monitor"].includes(agent.id) ? "В сети" : AGENT_STATES[agent.state].label;
}

export function agentRunningFor(agent: InfrastructureAgent, now = Date.now()) {
  if (agent.state !== "busy" || !agent.started_at) return null;
  const started = Date.parse(agent.started_at);
  if (!Number.isFinite(started)) return null;
  const total = Math.max(0, Math.floor((now - started) / 1000));
  const hours = Math.floor(total / 3600), minutes = Math.floor(total / 60) % 60, seconds = total % 60;
  return hours ? `${hours} ч ${minutes} мин` : minutes ? `${minutes} мин ${seconds} с` : `${seconds} с`;
}

export function agentHasProblem(agent: InfrastructureAgent) {
  return agent.state === "stale" || agent.state === "offline" || (agent.state === "disabled" && agent.waiting_count > 0);
}

export function summarizeAgents(agents: InfrastructureAgent[]) {
  return {
    total: agents.length, available: agents.filter((agent) => agent.state === "idle" || agent.state === "busy").length,
    busy: agents.filter((agent) => agent.state === "busy").length,
    disabled: agents.filter((agent) => agent.state === "disabled").length,
    problems: agents.filter(agentHasProblem),
  };
}

export function agentProblemKey(agents: InfrastructureAgent[]) {
  return agents.filter(agentHasProblem).map((agent) => `${agent.id}:${agent.state}`).sort().join("|");
}

export function agentDisclosureOpen(problem: string, expanded: boolean, choice: { problem: string; open: boolean } | null) {
  return choice?.problem === problem ? choice.open : expanded || !!problem;
}
