/** A single question that repeats the card heading is shown once, not twice. */
export function visibleQuestionPrompt(heading: string, prompt: string, questionCount: number): string | null {
  if (questionCount === 1 && heading.trim() === prompt.trim()) return null;
  return prompt;
}
