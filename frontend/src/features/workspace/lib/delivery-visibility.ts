const FINISHED = new Set(["succeeded", "failed", "cancelled"]);

/** Delivery files appear once the run has ended; an unknown (legacy) status counts as ended. */
export function shouldShowDeliveryFiles(status: string | undefined): boolean {
  return status === undefined || FINISHED.has(status);
}
