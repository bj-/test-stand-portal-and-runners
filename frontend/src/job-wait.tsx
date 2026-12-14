export function JobWaitReason({ job, fallback = false }: { job: { status: string; wait_reason?: string | null }; fallback?: boolean }) {
  const reason = job.status === "queued" ? job.wait_reason?.trim() || (fallback ? "Ждет свободного агента и стенд" : "") : "";
  return reason ? <p className="job-wait-reason" role="status">{reason}</p> : null;
}
