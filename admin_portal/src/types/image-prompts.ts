export type ImagePromptKind = 'background' | 'thumbnail';

export type ImagePromptStyleRecord = {
  id: string;
  kind: ImagePromptKind;
  name: string;
  prompt_text: string;
  text_template: string | null;
  is_active: boolean;
  sort_order: number;
  notes: string | null;
};

export type ImagePromptStyleListResponse = {
  items: ImagePromptStyleRecord[];
};

export type ImagePromptStyleCreateRequest = {
  kind: ImagePromptKind;
  name: string;
  prompt_text: string;
  text_template?: string | null;
  is_active: boolean;
  sort_order: number;
  notes?: string | null;
};

export type ImagePromptStyleUpdateRequest = Partial<ImagePromptStyleCreateRequest>;

export type ImagePromptImportResponse = {
  inserted_background: number;
  inserted_thumbnail: number;
  skipped_existing: number;
  skipped_empty: number;
  errors: string[];
};

export type ImagePromptDeleteAllResponse = {
  deleted: number;
  kind: ImagePromptKind;
};

export type ImagePromptReportProfileStyle = {
  style_id: string;
  kind: ImagePromptKind;
  name: string;
  uses: number;
  days_used: number;
  first_used_at: string | null;
  last_used_at: string | null;
};

export type ImagePromptReportProfile = {
  profile_id: string;
  profile_name: string;
  user_email: string | null;
  user_display_name: string | null;
  logo_available: boolean;
  prompt_uses: number;
  distinct_prompts: number;
  repeat_uses: number;
  first_used_at: string | null;
  last_used_at: string | null;
  styles: ImagePromptReportProfileStyle[];
};

export type ImagePromptReportStyleProfile = {
  profile_id: string;
  profile_name: string;
  user_email: string | null;
  user_display_name: string | null;
  logo_available: boolean;
  uses: number;
  first_used_at: string | null;
  last_used_at: string | null;
};

export type ImagePromptReportStyle = {
  style_id: string;
  kind: ImagePromptKind;
  name: string;
  uses: number;
  profile_count: number;
  first_used_at: string | null;
  last_used_at: string | null;
  profiles: ImagePromptReportStyleProfile[];
};

export type ImagePromptReportByDay = {
  usage_date: string;
  uses: number;
};

export type ImagePromptReportTotals = {
  prompt_uses: number;
  profiles: number;
  prompts_used: number;
  repeat_uses: number;
  first_used_at: string | null;
  last_used_at: string | null;
};

export type ImagePromptReportsResponse = {
  generated_at: string;
  filters: {
    kind: ImagePromptKind | null;
    days: number | null;
  };
  totals: ImagePromptReportTotals;
  profiles: ImagePromptReportProfile[];
  styles: ImagePromptReportStyle[];
  by_day: ImagePromptReportByDay[];
};
