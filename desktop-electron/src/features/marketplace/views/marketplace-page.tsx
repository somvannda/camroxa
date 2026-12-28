import { useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Icon } from "../../../components/icon";
import { Button } from "../../../components/button";
import { Card } from "../../../components/card";
import { Dialog, DialogClose, DialogContent } from "../../../components/dialog";
import { PageHeader } from "../../../components/page-header";
import { Badge } from "../../../components/status";
import { toast } from "../../../components/toast";
import { useErrorToast } from "../../../components/use-error-toast";
import { classNames, formatCount } from "../../../lib/format";
import { errorMessage } from "../../../lib/api";
import { MarketplaceCard, MarketplacePreview } from "../marketplace-card";
import {
  catalogSchema,
  formatPrice,
  hasUpdate,
  kindLabel,
  licenseLabel,
  mergeCatalogPages,
  normalizeSearch,
  schemaLabel,
  schemaPolicy,
  supportsPipeline,
} from "../marketplace-model";
import type { MarketplaceItem, MarketplaceKind } from "../marketplace-types";
import { useInstalledTemplates, useMarketplaceCatalog } from "../use-marketplace";

const LOAD_ERROR = "Unable to load the Marketplace right now.";
const KINDS: Array<{ key: MarketplaceKind; label: string }> = [
  { key: "all", label: "All" },
  { key: "video", label: "Video" },
  { key: "reel", label: "Reel" },
];

function SkeletonCard() {
  return (
    <Card className="overflow-hidden">
      <div className="aspect-video w-full animate-pulse bg-surface-2" />
      <div className="space-y-2 p-3">
        <div className="h-4 w-3/4 animate-pulse rounded bg-surface-2" />
        <div className="h-3 w-1/2 animate-pulse rounded bg-surface-2" />
        <div className="h-3 w-full animate-pulse rounded bg-surface-2" />
        <div className="h-8 w-24 animate-pulse rounded-control bg-surface-2" />
      </div>
    </Card>
  );
}

function MetaRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-border py-2 last:border-b-0">
      <dt className="text-caption text-text-muted">{label}</dt>
      <dd className="truncate text-meta text-text-primary" title={value}>
        {value}
      </dd>
    </div>
  );
}

export function MarketplacePage() {
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<MarketplaceKind>("all");
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [installingId, setInstallingId] = useState<string | null>(null);
  const [installError, setInstallError] = useState<{ itemId: string; message: string } | null>(null);
  const [detailItem, setDetailItem] = useState<MarketplaceItem | null>(null);
  const [reinstallItem, setReinstallItem] = useState<MarketplaceItem | null>(null);

  // Search is debounced 300 ms. A new search or kind starts its own list.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(normalizeSearch(searchInput));
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const catalog = useMarketplaceCatalog(kind, search);
  const installed = useInstalledTemplates();

  // The shell is notified after an install; refresh the local pickers too.
  useEffect(() => {
    return window.camxora.templates.onChange(() => {
      void queryClient.invalidateQueries({ queryKey: ["templates"] });
      void queryClient.invalidateQueries({ queryKey: ["marketplace-catalog"] });
    });
  }, [queryClient]);

  const installedVersions = useMemo(() => {
    const versions = new Map<string, string | null>();
    for (const template of installed.data ?? []) {
      if (template.marketplaceItemId) {
        versions.set(template.marketplaceItemId, template.marketplaceVersion ?? null);
      }
    }
    return versions;
  }, [installed.data]);

  const installedIds = useMemo(
    () => new Set(installedVersions.keys()),
    [installedVersions],
  );

  const reinstallRecord = reinstallItem
    ? (installed.data ?? []).find((template) => template.marketplaceItemId === reinstallItem.id)
    : undefined;

  const showStarters = !search && kind === "all";
  const catalogItems = useMemo(() => mergeCatalogPages(catalog.data?.pages ?? []), [catalog.data]);
  const starters = showStarters ? catalogItems.filter((item) => item.starter) : [];
  const gridItems =
    starters.length > 0 ? catalogItems.filter((item) => !item.starter) : catalogItems;

  const renderCard = (item: MarketplaceItem) => (
    <MarketplaceCard
      key={item.id}
      item={item}
      installed={installedIds.has(item.id)}
      installing={installingId === item.id}
      disabled={Boolean(installingId)}
      updateAvailable={hasUpdate(
        installedIds.has(item.id)
          ? { marketplaceVersion: installedVersions.get(item.id) }
          : undefined,
        item.version,
      )}
      onInstall={() => requestInstall(item)}
      onOpen={() => setDetailItem(item)}
    />
  );

  const total = catalog.data?.pages.at(-1)?.total ?? 0;
  const loading = catalog.isLoading && !catalog.data;
  const stale = catalog.isError && !catalog.isFetchNextPageError && Boolean(catalog.data);
  const failed = catalog.isError && !catalog.data;

  // Load the next page a little before the user reaches the end of the list.
  const moreRef = useRef<HTMLDivElement>(null);
  const canLoadMore =
    catalog.hasNextPage &&
    !catalog.isFetching &&
    !catalog.isPlaceholderData &&
    !catalog.isError;
  const { fetchNextPage } = catalog;
  useEffect(() => {
    const target = moreRef.current;
    if (!target || !canLoadMore) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) void fetchNextPage();
      },
      // The page scrolls inside <main>, so the margin must be measured from it.
      { root: target.closest("main"), rootMargin: "600px 0px" },
    );
    observer.observe(target);
    return () => observer.disconnect();
  }, [canLoadMore, fetchNextPage, catalogItems.length]);

  useErrorToast(
    catalog.isError && !catalog.isFetchNextPageError ? `${LOAD_ERROR} ${errorMessage(catalog.error)}` : null,
    {
      key: "marketplace-load",
      action: { label: "Retry", onClick: () => void catalog.refetch() },
    },
  );
  useEffect(() => {
    if (!installError) return;
    toast(installError.message, "danger", 6_000, {
      key: `marketplace-install:${installError.itemId}`,
    });
    setInstallError(null);
  }, [installError]);
  const filtered = kind !== "all" || Boolean(search);

  const invalidate = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["templates"] }),
      queryClient.invalidateQueries({ queryKey: ["marketplace-catalog"] }),
    ]);
  };

  const install = async (item: MarketplaceItem, reinstall: boolean) => {
    if (installingId) return;
    setInstallingId(item.id);
    setInstallError(null);
    try {
      const result = await window.camxora.templates.install({
        itemId: item.id,
        name: item.name,
        kind: item.kind,
        previewUrl: item.preview_url,
        reinstall,
      });
      if (!result.ok) {
        setInstallError({ itemId: item.id, message: result.error.message });
        toast(result.error.message, "danger");
        return;
      }
      toast(result.data.reinstalled ? "Template reinstalled" : "Template installed", "success");
      await invalidate();
    } catch (error) {
      const message = errorMessage(error);
      setInstallError({ itemId: item.id, message });
      toast(message, "danger");
    } finally {
      setInstallingId(null);
    }
  };

  const requestInstall = (item: MarketplaceItem) => {
    if (installingId) return;
    if (!supportsPipeline(catalogSchema(item))) {
      toast(schemaPolicy(catalogSchema(item)) ?? "This template is not supported.", "warning");
      return;
    }
    if (installedIds.has(item.id)) {
      setReinstallItem(item);
      return;
    }
    void install(item, false);
  };

  return (
    <div className="pb-6" data-testid="marketplace-workspace">
      <PageHeader
        eyebrow="Workspace"
        title="Marketplace"
        description="Browse Vizzy templates, inspect the preview and install one without restarting the app."
        actions={
          <>
            {stale ? <Badge tone="warning">Stale</Badge> : null}
            <span className="text-caption text-text-muted" data-testid="marketplace-total">
              {loading ? "" : `${formatCount(total)} template${total === 1 ? "" : "s"}`}
            </span>
            <Button
              variant="secondary"
              onClick={() => void catalog.refetch()}
              disabled={catalog.isFetching}
            >
              <Icon name="fa-rotate-right" size={14} className={catalog.isFetching ? "animate-spin" : undefined} />
              Refresh
            </Button>
          </>
        }
      />

      <div className="space-y-4 p-6">
        <div className="flex flex-wrap items-center gap-3">
          <div role="group" aria-label="Template kind" className="flex items-center gap-1 border-b border-border">
            {KINDS.map((entry) => (
              <button
                key={entry.key}
                aria-pressed={kind === entry.key}
                data-testid={`marketplace-kind-${entry.key}`}
                onClick={() => {
                  setKind(entry.key);
                }}
                className={classNames(
                  "-mb-px border-b-2 px-3 pb-1.5 pt-1 text-body transition-colors",
                  kind === entry.key
                    ? "border-accent text-text-primary"
                    : "border-transparent text-text-secondary hover:text-text-primary",
                )}
              >
                {entry.label}
              </button>
            ))}
          </div>

          <div className="relative ml-auto w-[280px] max-w-full">
            <Icon
              name="fa-magnifying-glass"
              size={14}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-text-muted"
            />
            <input
              type="search"
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder="Search templates"
              aria-label="Search templates"
              data-testid="marketplace-search"
              className="h-8 w-full rounded-control border border-border bg-surface-1 pl-8 pr-3 text-body text-text-primary placeholder:text-text-muted focus:border-accent focus:outline-none"
            />
          </div>
          <Button
            variant="ghost"
            onClick={() => {
              setSearchInput("");
              setKind("all");
            }}
            disabled={!filtered && !searchInput}
          >
            Clear filters
          </Button>
        </div>

        {loading ? (
          <div
            className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4"
            data-testid="marketplace-skeleton"
          >
            {Array.from({ length: 8 }, (_, index) => (
              <SkeletonCard key={index} />
            ))}
          </div>
        ) : failed ? (
          <Card className="p-6">
            <p className="text-body text-text-secondary" data-testid="marketplace-unavailable">
              The Marketplace is unavailable right now.
            </p>
            <Button className="mt-3" variant="secondary" onClick={() => void catalog.refetch()}>
              Retry
            </Button>
          </Card>
        ) : catalogItems.length === 0 ? (
          <Card className="p-6">
            <p className="text-body text-text-secondary" data-testid="marketplace-empty">
              No templates match this filter.
            </p>
            <Button
              className="mt-3"
              variant="secondary"
              onClick={() => {
                setSearchInput("");
                setKind("all");
              }}
            >
              Clear filters
            </Button>
          </Card>
        ) : (
          <>
            {starters.length > 0 ? (
              <section className="mb-5" data-testid="marketplace-starters">
                <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
                  <h2 className="font-display text-lg font-semibold tracking-[-0.02em] text-text-primary">
                    Start here
                  </h2>
                  <span className="text-meta text-text-muted">
                    Picked templates for your first run
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
                  {starters.map(renderCard)}
                </div>
              </section>
            ) : null}
            <div
              className={classNames(
                "grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4",
                catalog.isPlaceholderData ? "opacity-70" : undefined,
              )}
              data-testid="marketplace-grid"
            >
              {gridItems.map(renderCard)}
            </div>

            <div ref={moreRef} className="flex min-h-12 items-center justify-center" data-testid="marketplace-more">
              {catalog.isFetchNextPageError ? (
                <Button variant="secondary" onClick={() => void catalog.fetchNextPage()}>
                  Could not load more. Try again
                </Button>
              ) : catalog.hasNextPage ? (
                <span className="flex items-center gap-2 text-meta text-text-muted" role="status">
                  <Icon name="fa-spinner" size={13} className="animate-spin" />
                  Loading more templates…
                </span>
              ) : (
                <span className="text-meta text-text-muted">
                  {`All ${formatCount(total)} template${total === 1 ? "" : "s"} shown`}
                </span>
              )}
            </div>
          </>
        )}
      </div>

      <Dialog open={Boolean(detailItem)} onOpenChange={(open) => !open && setDetailItem(null)}>
        {detailItem ? (
          <DialogContent
            title={detailItem.name}
            description={`${detailItem.author || "Unknown author"} · ${kindLabel(detailItem.kind)}`}
            className="max-w-2xl"
          >
            <MarketplacePreview item={detailItem} className="aspect-video w-full rounded-control" large />
            <dl className="mt-4">
              <MetaRow label="Kind" value={kindLabel(detailItem.kind)} />
              <MetaRow label="Schema" value={schemaLabel(catalogSchema(detailItem))} />
              <MetaRow label="Version" value={detailItem.version || "Not listed"} />
              <MetaRow label="Licence" value={licenseLabel(detailItem)} />
              <MetaRow label="Price" value={formatPrice(detailItem.price)} />
              <MetaRow label="Tags" value={detailItem.tags?.join(", ") || "None"} />
              <MetaRow label="Item ID" value={detailItem.id} />
            </dl>
            {schemaPolicy(catalogSchema(detailItem)) ? (
              <p className="mt-3 rounded-control border border-danger/30 bg-danger-soft px-3 py-2 text-meta text-danger">
                {schemaPolicy(catalogSchema(detailItem))}
              </p>
            ) : null}
            <p className="mt-3 text-caption text-text-muted">
              {installedIds.has(detailItem.id)
                ? "Installed locally. Reinstalling keeps the same template identity."
                : "Installation downloads the bundle, validates template.json and manifest.json, then stores it locally. Installs are short and cannot be cancelled once the download starts."}
            </p>
            <div className="mt-4 flex justify-end gap-2">
              <DialogClose asChild>
                <Button variant="secondary">Close</Button>
              </DialogClose>
              <Button
                variant="primary"
                loading={installingId === detailItem.id}
                disabled={
                  Boolean(installingId) || !supportsPipeline(catalogSchema(detailItem))
                }
                onClick={() => requestInstall(detailItem)}
              >
                {!supportsPipeline(catalogSchema(detailItem))
                  ? "Not supported"
                  : installedIds.has(detailItem.id)
                    ? "Reinstall"
                    : "Install"}
              </Button>
            </div>
          </DialogContent>
        ) : null}
      </Dialog>

      <Dialog
        open={Boolean(reinstallItem)}
        onOpenChange={(open) => !open && setReinstallItem(null)}
      >
        <DialogContent
          title="Template already installed"
          description="This template is already installed. Do you want to reinstall it?"
        >
          <p className="text-body text-text-secondary">
            Reinstalling replaces the stored files and keeps the same local template identity. No
            duplicate record is created.
          </p>
          {reinstallRecord?.edited ? (
            <p className="mt-3 text-body text-warning">
              You edited this template locally since installing it. Updating replaces those edits
              with the catalog version — cancel if you want to keep your copy.
            </p>
          ) : null}
          <div className="mt-5 flex justify-end gap-2">
            <DialogClose asChild>
              <Button variant="secondary">Cancel</Button>
            </DialogClose>
            <Button
              variant="primary"
              loading={Boolean(installingId)}
              onClick={() => {
                const item = reinstallItem;
                setReinstallItem(null);
                if (item) void install(item, true);
              }}
            >
              Reinstall
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
