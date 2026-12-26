import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "../../components/button";
import { Card } from "../../components/card";
import { PageHeader } from "../../components/page-header";
import { Badge } from "../../components/status";
import { toast } from "../../components/toast";
import type { PublishKit } from "../../../electron/shared/types";
import { copyText } from "../progress/progress-clipboard";
import { clock, groupByBatch, type KitBatch } from "./kit-batches";
import { newMerges } from "./new-merges";

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  async function copy() {
    if (!(await copyText(text))) {
      toast("Could not copy. Select the text and press Ctrl+C.", "danger");
      return;
    }
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1500);
  }

  return (
    <Button
      variant="secondary"
      className="h-7 shrink-0 px-2.5"
      aria-label={`Copy ${label}`}
      onClick={() => void copy()}
    >
      {copied ? "Copied" : "Copy"}
    </Button>
  );
}

function CopyBlock({ title, note, text }: { title: string; note?: string; text: string }) {
  return (
    <section>
      <div className="mb-1.5 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-meta font-medium text-text-primary">{title}</h3>
          {note ? <p className="text-caption text-text-muted">{note}</p> : null}
        </div>
        <CopyButton text={text} label={title.toLowerCase()} />
      </div>
      <pre className="max-h-64 select-text overflow-auto whitespace-pre-wrap break-words rounded-control border border-border bg-surface-2 px-3 py-2 font-sans text-body text-text-primary">
        {text}
      </pre>
    </section>
  );
}

function SongList({ kit }: { kit: PublishKit }) {
  if (kit.tracks.length === 0) {
    return (
      <p className="text-meta text-text-secondary">
        This album was merged before song lists were saved. Merge it again to see its songs.
      </p>
    );
  }
  return (
    <section>
      <h3 className="mb-1.5 text-meta font-medium text-text-primary">
        Songs in this video ({kit.tracks.length})
      </h3>
      <ol className="divide-y divide-border rounded-control border border-border" data-testid="kit-songs">
        {kit.tracks.map((track, index) => (
          <li key={`${index}-${track.title}`} className="flex items-baseline gap-3 px-3 py-1.5">
            <span className="w-14 shrink-0 text-caption tabular-nums text-text-muted">
              {clock(track.startSec)}
            </span>
            <span className="min-w-0 flex-1 truncate text-body text-text-primary">
              {index + 1}. {track.title}
            </span>
            <span className="shrink-0 text-caption text-text-muted">
              {[
                index === 0 ? "Opens the video" : "",
                track.dropSec === null ? "" : `first drop ${clock(track.dropSec)}`,
                clock(track.durationSec),
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** One generation batch. Each of its channels has its own merged video and text. */
export function KitCard({ batch }: { batch: KitBatch }) {
  const [selected, setSelected] = useState(batch.kits[0].batchId);
  const kit = batch.kits.find((item) => item.batchId === selected) ?? batch.kits[0];
  return (
    <Card className="space-y-4 p-4" data-testid="publish-kit-card">
      {batch.kits.length > 1 ? (
        <div className="flex flex-wrap gap-2" role="group" aria-label="Channel">
          {batch.kits.map((item) => (
            <Button
              key={item.batchId}
              variant={item === kit ? "primary" : "secondary"}
              aria-pressed={item === kit}
              onClick={() => setSelected(item.batchId)}
            >
              {item.channel}
            </Button>
          ))}
        </div>
      ) : null}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="truncate text-title font-semibold text-text-primary">{kit.album}</h2>
          <p className="truncate text-caption text-text-muted" title={kit.mergedPath}>
            {[kit.channel, kit.length, new Date(kit.mergedAt).toLocaleString(), kit.mergedName]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </div>
        {kit.theme ? <Badge tone="neutral">{kit.theme}</Badge> : null}
      </div>

      <SongList kit={kit} />

      <section>
        <h3 className="mb-1.5 text-meta font-medium text-text-primary">Recommended titles</h3>
        <ul className="divide-y divide-border rounded-control border border-border">
          {kit.titles.map((title) => (
            <li key={title.text} className="flex items-center justify-between gap-3 px-3 py-2">
              <div className="min-w-0">
                <p className="select-text break-words text-body text-text-primary">{title.text}</p>
                <p className="text-caption text-text-muted">
                  {title.text.length} / 100 characters
                  {title.alreadyUsed ? " · already used on this channel" : ""}
                </p>
              </div>
              <CopyButton text={title.text} label={`title: ${title.text}`} />
            </li>
          ))}
        </ul>
      </section>

      <CopyBlock title="YouTube description" text={kit.description} />
      {kit.tags.length ? <CopyBlock title="Tags" text={kit.tags.join(", ")} /> : null}
      <CopyBlock title="Thumbnail text" text={kit.thumbnailText} />
      {kit.sunoPrompt ? (
        <CopyBlock
          title="Song description for the next run"
          note="For Suno's style box. In Camxora, pick Bass Recipe A, B or C instead: they include the lyric layout."
          text={kit.sunoPrompt}
        />
      ) : null}
    </Card>
  );
}

export function PublishKitPage() {
  const [kits, setKits] = useState<PublishKit[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const mounted = useRef(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await window.camxora.youtube.kits();
      if (!mounted.current) return;
      if (response.ok) {
        setKits(response.data);
        setError(null);
      } else {
        setError(response.error.message);
      }
    } catch {
      if (mounted.current) setError("The publish kits could not be loaded.");
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void load();
    let seen: Map<string, string> | null = null;
    // Reload only when an album was merged, not on every render tick.
    const check = async () => {
      const response = await window.camxora.pipeline.list().catch(() => null);
      if (!mounted.current || !response?.ok) return;
      const result = newMerges(seen, response.data.batches);
      seen = result.seen;
      if (result.fresh.length > 0) void load();
    };
    void check();
    const stop = window.camxora.pipeline.onChange(() => void check());
    return () => {
      mounted.current = false;
      stop();
    };
  }, [load]);

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        eyebrow="Create"
        title="Publish Kit"
        description="One kit per batch: its songs, titles, description and prompts, ready to copy."
        actions={
          <Button variant="secondary" loading={loading} onClick={() => void load()}>
            Refresh
          </Button>
        }
      />
      <div className="space-y-4 p-6">
        {error ? (
          <p className="text-body text-danger" role="alert">
            {error}
          </p>
        ) : null}
        {kits === null && !error ? <p className="text-body text-text-secondary">Loading…</p> : null}
        {kits?.length === 0 ? (
          <Card className="p-6">
            <p className="text-body text-text-primary">No merged albums on this computer yet.</p>
            <p className="mt-1 text-meta text-text-secondary">
              When a 16:9 merge finishes, its titles and description appear here.
            </p>
          </Card>
        ) : null}
        {groupByBatch(kits ?? []).map((batch) => (
          <KitCard key={batch.runId} batch={batch} />
        ))}
      </div>
    </div>
  );
}
