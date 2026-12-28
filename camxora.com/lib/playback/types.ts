export type HoldSeekResult = {
  from: number;
  target: number;
  after: number;
  ok: boolean;
  err?: string;
  skipped?: boolean;
};
