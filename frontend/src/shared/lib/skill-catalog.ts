import type { UserPromptCommand } from "../api/account-settings-api.ts";

export interface SkillSummaryItem {
  id: string;
  name: string;
  display_name?: string;
  owner_id: string | null;
  visibility: "builtin" | "private" | "community";
  summary?: string;
  status?: string;
}

export function skillDisplayName(skill: Pick<SkillSummaryItem, "display_name" | "name">): string {
  return skill.display_name?.trim() || skill.name;
}

export function splitSkillsByReadiness<T extends SkillSummaryItem>(skills: T[], accountId: string) {
  const ready: T[] = [];
  const mine: T[] = [];

  for (const skill of skills) {
    if (skill.owner_id === accountId) {
      mine.push(skill);
    } else if (skill.visibility === "builtin") {
      ready.push(skill);
    }
  }
  return { ready, mine };
}

export function matchPromptCommands(
  draft: string,
  commands: UserPromptCommand[],
): UserPromptCommand[] {
  if (!draft.startsWith("/")) return [];
  const firstLine = draft.split(/\r?\n/, 1)[0];
  if (firstLine.includes(" ")) return [];
  const needle = firstLine.slice(1).toLowerCase();
  return commands
    .filter(
      (cmd) =>
        !needle ||
        cmd.trigger.toLowerCase().includes(needle) ||
        cmd.title.toLowerCase().includes(needle),
    )
    .slice(0, 6);
}
