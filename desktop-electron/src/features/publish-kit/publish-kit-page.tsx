import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "../../components/button";
import { Card } from "../../components/card";
import { PageHeader } from "../../components/page-header";
import { Badge } from "../../components/status";
import { toast } from "../../components/toast";
import type { PublishKit } from "../../../electron/shared/types";
import { copyText } from "../progress/progress-clipboard";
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

export function KitCard({ kit }: { kit: PublishKit }) {
  return (
    <Card className="space-y-4 p-4" data-testid="publish-kit-card">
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
          note="Paste it as a music description, or into Suno's style box."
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
        description="Titles, a description and prompts for every merged 16:9 album, ready to copy."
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
        {kits?.map((kit) => <KitCard key={kit.batchId} kit={kit} />)}
      </div>
    </div>
  );
}
