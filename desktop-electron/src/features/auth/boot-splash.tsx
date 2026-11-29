import logoUrl from "../../assets/brand/camxora-logo.svg";

export function BootSplash() {
  return (
    <div className="flex h-full items-center justify-center bg-bg">
      <div className="flex flex-col items-center gap-4">
        <img
          src={logoUrl}
          alt=""
          aria-hidden="true"
          className="h-16 w-16 rounded-[16px]"
          draggable={false}
        />
        <div className="text-meta font-semibold tracking-[0.16em] text-text-primary">CAMXORA</div>
        <div className="h-0.5 w-32 overflow-hidden rounded-full bg-surface-3">
          <div className="h-full w-1/2 animate-pulse rounded-full bg-accent" />
        </div>
        <p className="text-caption text-text-muted">Preparing your studio</p>
      </div>
    </div>
  );
}
