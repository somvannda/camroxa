import { useState } from "react";
import { Button } from "../../../components/button";
import { Card } from "../../../components/card";
import { Dialog, DialogContent } from "../../../components/dialog";
import { Field } from "../../../components/field";
import { Input } from "../../../components/input";
import { Badge, StatusDot } from "../../../components/status";
import { classNames } from "../../../lib/format";
import { formatCredits } from "../music-costs";
import {
  nextPresetName,
  PRESET_LIMIT,
  PRESET_NAME_MAX,
  presetNameError,
  type MusicPreset,
} from "../music-presets";
import { activeBatches, type SessionRun } from "../music-session-store";

export interface SessionView {
  preset: MusicPreset;
  missing: string[];
  active: boolean;
  modified: boolean;
  /** Credits for the current dates and automation; null when unknown. */
  cost: number | null;
  run: SessionRun | undefined;
}

interface MusicSessionsCardProps {
  sessions: SessionView[];
  ready: boolean;
  saving: boolean;
  /** The page is submitting its own run, so its selection must not change. */
  locked: boolean;
  /** Why the current page selection cannot be saved; empty when it can. */
  saveBlockedReason: string;
  runBlockedReason: string;
  onSelect: (preset: MusicPreset) => void;
  onRun: (preset: MusicPreset) => void;
  /** These resolve to true when the change was stored. */
  onCreate: (name: string) => Promise<boolean>;
  onUpdate: (preset: MusicPreset) => Promise<boolean>;
  onRename: (preset: MusicPreset, name: string) => Promise<boolean>;
  onDelete: (preset: MusicPreset) => Promise<boolean>;
}

type DialogState =
  | { kind: "create" }
  | { kind: "rename" | "delete"; preset: MusicPreset }
  | null;

function batchTone(status: string): "neutral" | "success" | "warning" | "danger" {
  if (status === "completed") return "success";
  if (status === "failed") return "danger";
  if (status === "partial") return "warning";
  return "neutral";
}

export function MusicSessionsCard({
  sessions,
  ready,
  saving,
  locked,
  saveBlockedReason,
  runBlockedReason,
  onSelect,
  onRun,
  onCreate,
  onUpdate,
  onRename,
  onDelete,
}: MusicSessionsCardProps) {
  const [dialog, setDialog] = useState<DialogState>(null);
  const [name, setName] = useState("");
  const presets = sessions.map((session) => session.preset);
  const full = presets.length >= PRESET_LIMIT;
  const runningCount = sessions.filter(
    ({ run }) => run?.submitting || activeBatches(run).length > 0,
  ).length;

  const ownId = dialog?.kind === "rename" ? dialog.preset.id : "";
  const nameError = presetNameError(name, presets, ownId);

  const submitDialog = async () => {
    if (!dialog || saving) return;
    if (dialog.kind !== "delete" && nameError) return;
    const stored =
      dialog.kind === "create"
        ? await onCreate(name)
        : dialog.kind === "rename"
          ? await onRename(dialog.preset, name)
          : await onDelete(dialog.preset);
    if (stored) setDialog(null);
  };

  return (
    <Card className="p-4" data-testid="music-sessions">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-title font-semibold text-text-primary">Sessions</h2>
          <p className="mt-0.5 text-meta text-text-secondary">
            Each session keeps its channels, description and songs per batch. Dates and automation
            come from this page. Sessions can run at the same time.
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-3">
          {runningCount > 0 ? (
            <span data-testid="sessions-running">
              <Badge tone="accent">{runningCount} running</Badge>
            </span>
          ) : null}
          <Button
            disabled={!ready || saving || full || Boolean(saveBlockedReason)}
            title={full ? `You can save up to ${PRESET_LIMIT} sessions.` : saveBlockedReason || undefined}
            onClick={() => {
              setName(nextPresetName(presets));
              setDialog({ kind: "create" });
            }}
            data-testid="session-save-new"
          >
            Save as new session
          </Button>
        </div>
      </div>

      {sessions.length === 0 ? (
        <p
          className="mt-3 rounded-control border border-dashed border-border px-3 py-4 text-meta text-text-secondary"
          data-testid="sessions-empty"
        >
          No saved sessions. Choose channels, a description and songs per batch below, then save
          them as a session.
        </p>
      ) : (
        <ul className="mt-3 grid gap-3 lg:grid-cols-2" aria-label="Sessions">
          {sessions.map(({ preset, missing, active, modified, cost, run }) => {
            const running = activeBatches(run).length;
            return (
              <li
                key={preset.id}
                className={classNames(
                  "flex min-w-0 flex-col rounded-control border p-3",
                  active ? "border-accent bg-accent-soft" : "border-border bg-surface-2",
                )}
                data-testid={`session-${preset.id}`}
              >
                <div className="flex items-center gap-2">
                  <h3
                    className="min-w-0 truncate text-body font-semibold text-text-primary"
                    title={preset.name}
                  >
                    {preset.name}
                  </h3>
                  {active ? <Badge tone="accent">Selected</Badge> : null}
                  {active && modified ? <Badge tone="warning">Modified</Badge> : null}
                </div>

                <ul className="mt-2 space-y-0.5 text-body-sm text-text-primary">
                  {preset.primary.map((ref, index) => (
                    <li key={`${ref.id}-${ref.name}`} className="truncate">
                      {ref.name} ↔ {preset.secondary[index].name}
                    </li>
                  ))}
                </ul>
                <p className="mt-1.5 text-meta text-text-secondary">
                  {preset.description.name || "No description"} · {preset.songCount}{" "}
                  {preset.songCount === 1 ? "song" : "songs"} per batch
                  {cost === null ? "" : ` · ${formatCredits(cost)} credits`}
                </p>

                {missing.length > 0 ? (
                  <p className="mt-1.5 text-meta text-warning" role="alert">
                    Not found in this account: {missing.join(", ")}. Select the session, choose a
                    replacement and save the changes.
                  </p>
                ) : null}

                {run && (run.message || run.batches.length > 0) ? (
                  <div className="mt-2 space-y-0.5" data-testid={`session-status-${preset.id}`}>
                    {run.message ? (
                      <p
                        className={classNames(
                          "text-meta",
                          run.problem ? "text-danger" : "text-text-secondary",
                        )}
                        role={run.problem ? "alert" : undefined}
                      >
                        {run.message}
                      </p>
                    ) : null}
                    <ul className="max-h-24 space-y-0.5 overflow-y-auto">
                      {run.batches.map((batch) => (
                        <li key={batch.id}>
                          <StatusDot
                            tone={batchTone(batch.status)}
                            label={`${batch.label}: ${batch.text}`}
                          />
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                <div className="mt-auto flex flex-wrap items-center gap-2 pt-3">
                  <Button
                    variant="primary"
                    loading={run?.submitting}
                    disabled={!ready || missing.length > 0 || Boolean(runBlockedReason)}
                    title={runBlockedReason || undefined}
                    onClick={() => onRun(preset)}
                    data-testid={`session-run-${preset.id}`}
                  >
                    {run?.submitting ? "Starting..." : running > 0 ? "Run again" : "Run"}
                  </Button>
                  <Button
                    disabled={!ready || locked || (active && !modified)}
                    onClick={() => onSelect(preset)}
                    data-testid={`session-select-${preset.id}`}
                  >
                    {active && modified ? "Revert" : "Select"}
                  </Button>
                  {active && modified ? (
                    <Button
                      disabled={!ready || saving || Boolean(saveBlockedReason)}
                      title={saveBlockedReason || undefined}
                      onClick={() => void onUpdate(preset)}
                      data-testid={`session-update-${preset.id}`}
                    >
                      Save changes
                    </Button>
                  ) : null}
                  <span className="ml-auto flex">
                    <Button
                      variant="ghost"
                      className="px-2"
                      disabled={!ready || saving}
                      onClick={() => {
                        setName(preset.name);
                        setDialog({ kind: "rename", preset });
                      }}
                      data-testid={`session-rename-${preset.id}`}
                    >
                      Rename
                    </Button>
                    <Button
                      variant="ghost"
                      className="px-2"
                      disabled={!ready || saving}
                      onClick={() => setDialog({ kind: "delete", preset })}
                      data-testid={`session-delete-${preset.id}`}
                    >
                      Delete
                    </Button>
                  </span>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <Dialog open={dialog !== null} onOpenChange={(open) => (open ? undefined : setDialog(null))}>
        {dialog ? (
          <DialogContent
            title={
              dialog.kind === "create"
                ? "Save as new session"
                : dialog.kind === "rename"
                  ? "Rename session"
                  : `Delete ${dialog.preset.name}?`
            }
            description={
              dialog.kind === "create"
                ? "Saves the channels, description and songs per batch shown on this page."
                : dialog.kind === "delete"
                  ? "This removes the saved session. Batches it already started keep running."
                  : undefined
            }
          >
            <form
              onSubmit={(event) => {
                event.preventDefault();
                void submitDialog();
              }}
            >
              {dialog.kind === "delete" ? null : (
                <Field id="session-name" label="Name" error={nameError || undefined}>
                  <Input
                    id="session-name"
                    value={name}
                    maxLength={PRESET_NAME_MAX}
                    invalid={Boolean(nameError)}
                    onChange={(event) => setName(event.target.value)}
                    data-testid="session-name"
                  />
                </Field>
              )}
              <div className="mt-4 flex justify-end gap-2">
                <Button type="button" onClick={() => setDialog(null)}>
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant={dialog.kind === "delete" ? "danger" : "primary"}
                  loading={saving}
                  disabled={dialog.kind !== "delete" && Boolean(nameError)}
                  data-testid="session-dialog-confirm"
                >
                  {dialog.kind === "delete" ? "Delete" : "Save"}
                </Button>
              </div>
            </form>
          </DialogContent>
        ) : null}
      </Dialog>
    </Card>
  );
}
