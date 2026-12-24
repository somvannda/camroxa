import { test } from "node:test";
import assert from "node:assert/strict";
import { nextAlertAction, type AlertNotificationState } from "../src/alertRepeat.js";

const HOUR = 60 * 60_000;
const THREE_HOURS = 3 * HOUR;

function state(severity: string, lastSentAt: number): AlertNotificationState {
  return { severity, lastSentAt };
}

test("new alert notifies immediately", () => {
  assert.equal(nextAlertAction(undefined, "warning", 1_000, THREE_HOURS), "notify");
});

test("severity change notifies immediately, even inside the repeat window", () => {
  assert.equal(
    nextAlertAction(state("warning", 1_000), "critical", 1_000 + 5 * 60_000, THREE_HOURS),
    "notify",
  );
});

test("same severity stays quiet until the repeat interval elapses", () => {
  const sent = 1_000;
  assert.equal(
    nextAlertAction(state("warning", sent), "warning", sent + THREE_HOURS - 1, THREE_HOURS),
    "none",
  );
  assert.equal(
    nextAlertAction(state("warning", sent), "warning", sent + THREE_HOURS, THREE_HOURS),
    "repeat",
  );
  assert.equal(
    nextAlertAction(state("warning", sent), "warning", sent + 8 * HOUR, THREE_HOURS),
    "repeat",
  );
});

test("a zero or negative repeat interval disables reminders", () => {
  const sent = 1_000;
  assert.equal(
    nextAlertAction(state("warning", sent), "warning", sent + 100 * HOUR, 0),
    "none",
  );
  assert.equal(
    nextAlertAction(state("warning", sent), "warning", sent + 100 * HOUR, -1),
    "none",
  );
});

test("ops alerts repeat every 3 hours by default", async () => {
  if (process.env.ALERT_REPEAT_INTERVAL_MS === undefined) {
    const { config } = await import("../src/config.js");
    assert.equal(config.alerts.repeatIntervalMs, THREE_HOURS);
  }
});
