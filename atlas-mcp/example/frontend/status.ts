// Normalize the status received from an application.
export function displayStatus(value: string): string {
  return value === "ready" ? "Ready" : "Unavailable";
}
