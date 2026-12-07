import { displayStatus } from "./status";

// Build user-facing text for the status panel.
export function renderStatus(value: string): string {
  return `Status: ${displayStatus(value)}`;
}
