export interface AdminToolTotals {
  calls: number; ok: number; partial: number; empty: number; error: number;
  avg_ms: number | null; max_ms: number | null;
}
export interface AdminToolUsageTool extends AdminToolTotals {
  tool: string; source: string | null; error_codes: Record<string, number>;
}
export interface AdminSkillUsage { skill_id: string; reads: number; activated: boolean }
export interface AdminRunToolUsage {
  run_id: string; status: string; mode: string; recorded: boolean;
  totals: AdminToolTotals; tools: AdminToolUsageTool[]; skills: AdminSkillUsage[];
}
export interface AdminToolUsage {
  conversation_id: string; totals: AdminToolTotals; runs: AdminRunToolUsage[];
}

export function validateToolUsage(value: unknown): AdminToolUsage {
  const v = value as AdminToolUsage | null;
  if (!v || typeof v !== "object" || !Array.isArray(v.runs) || !v.totals) throw new Error("invalid_response");
  for (const run of v.runs) {
    if (!run || !run.run_id || typeof run.recorded !== "boolean" || !run.totals || !Array.isArray(run.tools) || !Array.isArray(run.skills)) {
      throw new Error("invalid_response");
    }
  }
  return v;
}
