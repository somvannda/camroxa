import { useCallback, useEffect, useState } from "react";
import { Button } from "../../../components/button";
import { Card } from "../../../components/card";
import { Input } from "../../../components/input";
import { Badge } from "../../../components/status";
import { toast } from "../../../components/toast";
import { apiRequest, errorMessage } from "../../../lib/api";
import { classNames } from "../../../lib/format";
import {
  CONTRIBUTION_ROLES,
  CONTRIBUTION_VALUES,
  DECLARED_TIERS,
  booleanLabel,
  declarationLabel,
  defaultEvidence,
  royaltyLabel,
  tierTone,
  type AiTier,
  type ContributionRole,
  type ContributionValue,
  type DistributorDeclaration,
  type ProvenanceRow,
  type ReleasePassport,
} from "../release-passport";
import { SelectField } from "./music-ui";

interface ReleasePassportCardProps {
  songId: string;
  songTitle?: string | null;
}

type LicenceChoice = "true" | "false" | "unknown";

export function ReleasePassportCard({ songId, songTitle }: ReleasePassportCardProps) {
  const [evidence, setEvidence] = useState<Record<ContributionRole, ContributionValue>>(
    defaultEvidence,
  );
  const [provider, setProvider] = useState("Suno");
  const [licensed, setLicensed] = useState<LicenceChoice>("true");
  const [declaredTier, setDeclaredTier] = useState<AiTier | "">("");
  const [passport, setPassport] = useState<ReleasePassport | null>(null);
  const [declaration, setDeclaration] = useState<DistributorDeclaration | null>(null);
  const [hasSaved, setHasSaved] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState("");

  const currentBody = useCallback(
    () => ({
      title: songTitle || null,
      contributions: evidence,
      models: [
        {
          provider: provider.trim() || "Unknown",
          licensed: licensed === "unknown" ? null : licensed === "true",
        },
      ],
      declared_tier: declaredTier || null,
    }),
    [declaredTier, evidence, licensed, provider, songTitle],
  );

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    apiRequest<{
      provenance: ProvenanceRow | null;
      passport: ReleasePassport;
      declaration?: DistributorDeclaration;
    }>({
      method: "GET",
      path: `/provenance/tracks/${songId}`,
    })
      .then((response) => {
        if (cancelled) return;
        const row = response.provenance;
        if (row) {
          setEvidence({ ...defaultEvidence(), ...row.contributions });
          const model = row.models?.[0];
          setProvider(model?.provider || "Suno");
          setLicensed(
            model?.licensed === true ? "true" : model?.licensed === false ? "false" : "unknown",
          );
          setDeclaredTier(row.declared_tier ?? "");
          setPassport(response.passport);
          setDeclaration(response.declaration ?? null);
          setHasSaved(true);
          setDirty(false);
        } else {
          setEvidence(defaultEvidence());
          setPassport(response.passport);
          setDeclaration(response.declaration ?? null);
          setHasSaved(false);
          setDirty(true);
        }
      })
      .catch((cause) => {
        if (!cancelled) setError(errorMessage(cause));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [songId]);

  // Live preview while the evidence is dirty. The server owns the tier rules,
  // so the editor never duplicates the classification.
  useEffect(() => {
    if (!dirty || loading) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      apiRequest<{ passport: ReleasePassport; declaration?: DistributorDeclaration }>({
        method: "POST",
        path: `/provenance/tracks/${songId}/preview`,
        body: currentBody(),
      })
        .then((response) => {
          if (!cancelled) {
            setPassport(response.passport);
            setDeclaration(response.declaration ?? null);
          }
        })
        .catch((cause) => {
          if (!cancelled) setError(errorMessage(cause));
        });
    }, 350);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [currentBody, dirty, loading, songId]);

  const updateEvidence = (role: ContributionRole, value: ContributionValue) => {
    setEvidence((current) => ({ ...current, [role]: value }));
    setDirty(true);
  };

  const markHuman = (role: ContributionRole) => {
    updateEvidence(role, "human");
  };

  const save = async () => {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      const response = await apiRequest<{
        passport: ReleasePassport;
        declaration?: DistributorDeclaration;
      }>({
        method: "PUT",
        path: `/provenance/tracks/${songId}`,
        body: currentBody(),
      });
      setPassport(response.passport);
      setDeclaration(response.declaration ?? null);
      setHasSaved(true);
      setDirty(false);
      toast("Release Passport saved.", "success");
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setSaving(false);
    }
  };

  const copyJson = async () => {
    if (!passport) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(passport, null, 2));
      toast("Passport JSON copied.", "success");
    } catch {
      toast("Unable to copy the passport JSON.", "danger");
    }
  };

  const tier = passport?.tier ?? "unknown";

  return (
    <Card className="p-4" data-testid="release-passport">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-title font-semibold text-text-primary">Release Passport</h2>
          <p className="mt-0.5 max-w-2xl text-meta text-text-secondary">
            {songTitle ? `${songTitle} · ` : ""}
            Record what a human made and what AI made. The server classifies the track and shows
            the payout and store verdict before you export.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge tone={tierTone(tier)}>{passport?.tier_label ?? "Unknown"}</Badge>
          {dirty ? <span className="text-caption text-text-muted">Unsaved</span> : null}
          <Button variant="ghost" disabled={!passport} onClick={() => void copyJson()}>
            Copy JSON
          </Button>
          <Button variant="primary" loading={saving} disabled={loading || !dirty} onClick={() => void save()}>
            Save passport
          </Button>
        </div>
      </div>

      {error ? (
        <p className="mt-3 rounded-control border border-danger/30 bg-danger-soft px-3 py-2 text-meta text-danger">
          {error}
        </p>
      ) : null}

      <div className="mt-4 rounded-control border border-accent-line bg-accent-soft px-3 py-2.5">
        <p className="text-caption font-medium text-accent">Quick human layer</p>
        <p className="mt-0.5 text-meta text-text-secondary">
          A real human contribution moves the track from Fully Gen AI to Partly Gen AI and keeps
          YouTube subscription payouts.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => markHuman("vocals")}>
            I recorded vocals
          </Button>
          <Button variant="secondary" onClick={() => markHuman("lyrics")}>
            I wrote the lyrics
          </Button>
          <Button variant="secondary" onClick={() => markHuman("instrumentation")}>
            I played an instrument
          </Button>
          <Button variant="secondary" onClick={() => markHuman("composition")}>
            I composed the melody
          </Button>
        </div>
      </div>

      <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {CONTRIBUTION_ROLES.map((role) => (
          <div key={role.key}>
            <SelectField
              id={`provenance-${role.key}`}
              label={role.label}
              value={evidence[role.key]}
              options={CONTRIBUTION_VALUES.map((value) => ({
                value: value.value,
                label: value.label,
              }))}
              onChange={(value) => updateEvidence(role.key, value as ContributionValue)}
              testId={`provenance-${role.key}`}
            />
            <p className="mt-1 text-caption text-text-muted">{role.hint}</p>
          </div>
        ))}
      </div>

      <div className="mt-4 grid gap-3 sm:grid-cols-3">
        <div>
          <label className="text-label text-text-secondary" htmlFor="provenance-provider">
            Model provider
          </label>
          <Input
            id="provenance-provider"
            className="mt-1"
            value={provider}
            onChange={(event) => {
              setProvider(event.target.value);
              setDirty(true);
            }}
          />
        </div>
        <SelectField
          id="provenance-licensed"
          label="Training data licence"
          value={licensed}
          options={[
            { value: "true", label: "Licensed for release" },
            { value: "false", label: "Not licensed" },
            { value: "unknown", label: "Not verified" },
          ]}
          onChange={(value) => {
            setLicensed(value as LicenceChoice);
            setDirty(true);
          }}
        />
        <SelectField
          id="provenance-declared"
          label="Tier you will declare"
          value={declaredTier}
          options={[
            { value: "", label: "Not set" },
            ...DECLARED_TIERS.map((tierOption) => ({
              value: tierOption.value,
              label: tierOption.label,
            })),
          ]}
          onChange={(value) => {
            setDeclaredTier(value as AiTier | "");
            setDirty(true);
          }}
        />
      </div>

      {passport ? (
        <div className="mt-4 grid gap-4 lg:grid-cols-[1.05fr_0.95fr]">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={tierTone(passport.tier)}>{passport.tier_label}</Badge>
              <span className="text-caption text-text-muted">
                Confidence {passport.confidence}
              </span>
              {hasSaved ? (
                <span className="text-caption text-text-muted">Saved</span>
              ) : (
                <span className="text-caption text-text-muted">Preview only</span>
              )}
            </div>
            <p className="mt-2 text-meta text-text-secondary">{passport.rationale[0]}</p>

            <div className="mt-3 space-y-2">
              {passport.warnings.length === 0 ? (
                <p className="text-meta text-text-secondary">
                  No policy warnings. This release is payout-eligible on every supported store.
                </p>
              ) : (
                passport.warnings.map((warning) => (
                  <div
                    key={warning.code}
                    className={classNames(
                      "rounded-control border px-3 py-2",
                      warning.severity === "critical"
                        ? "border-danger/30 bg-danger-soft"
                        : warning.severity === "warning"
                          ? "border-warning/30 bg-warning-soft"
                          : "border-border bg-surface-2",
                    )}
                  >
                    <p
                      className={classNames(
                        "text-caption font-medium",
                        warning.severity === "critical"
                          ? "text-danger"
                          : warning.severity === "warning"
                            ? "text-warning"
                            : "text-text-secondary",
                      )}
                    >
                      {warning.message}
                    </p>
                    {warning.action ? (
                      <p className="mt-0.5 text-caption text-text-muted">{warning.action}</p>
                    ) : null}
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="grid gap-2 sm:grid-cols-2">
            {passport.platforms.map((platform) => (
              <div
                key={platform.id}
                className="rounded-control border border-border bg-surface-2 px-3 py-2"
              >
                <p className="text-caption font-medium text-text-primary">{platform.label}</p>
                <p className="mt-0.5 text-caption text-text-secondary">
                  {royaltyLabel(platform.royalties)}
                </p>
                <p className="text-caption text-text-muted">
                  {platform.distribution === "blocked"
                    ? "Delivery blocked"
                    : platform.distribution === "restricted"
                      ? "Delivery restricted"
                      : "Delivery allowed"}
                </p>
              </div>
            ))}
            {declaration ? (
              <div className="rounded-control border border-border bg-surface-2 px-3 py-2 sm:col-span-2">
                <p className="text-caption font-medium text-text-primary">Distributor declaration</p>
                <dl className="mt-1 grid grid-cols-2 gap-x-3 gap-y-1">
                  <div>
                    <dt className="text-caption text-text-muted">DDEX contains_ai</dt>
                    <dd className="text-caption text-text-secondary">
                      {declarationLabel(declaration.contains_ai)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-caption text-text-muted">DistroKid audio</dt>
                    <dd className="text-caption text-text-secondary">
                      {declarationLabel(declaration.distrokid_audio)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-caption text-text-muted">Lyrics by AI</dt>
                    <dd className="text-caption text-text-secondary">
                      {booleanLabel(declaration.distrokid_lyrics_ai)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-caption text-text-muted">Music by AI</dt>
                    <dd className="text-caption text-text-secondary">
                      {booleanLabel(declaration.distrokid_music_ai)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-caption text-text-muted">Tidal delivery</dt>
                    <dd className="text-caption text-text-secondary">
                      {declaration.tidal_delivery === "reject" ? "Reject" : "Allow"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-caption text-text-muted">AI persona</dt>
                    <dd className="text-caption text-text-secondary">
                      {declaration.artist_is_ai_persona === null
                        ? "Confirm manually"
                        : booleanLabel(declaration.artist_is_ai_persona)}
                    </dd>
                  </div>
                </dl>
                {declaration.notes[0] ? (
                  <p className="mt-1 text-caption text-text-muted">{declaration.notes[0]}</p>
                ) : null}
              </div>
            ) : null}
          </div>
        </div>
      ) : (
        <p className="mt-4 text-meta text-text-secondary">
          {loading ? "Loading passport..." : "No passport computed yet."}
        </p>
      )}
    </Card>
  );
}
