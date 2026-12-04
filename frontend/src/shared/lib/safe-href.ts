/** Only real http(s), mailto and in-site paths are clickable; anything else would open the current page. */
export function isNavigableHref(href: string | undefined): boolean {
  const value = (href ?? "").trim();
  return /^(?:https?:\/\/|mailto:)/i.test(value) || /^\/(?!\/)/.test(value);
}
