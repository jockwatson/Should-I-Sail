export type UnitSystem = "traditional" | "imperial" | "metric";
export type WindUnit = "kn" | "mph" | "kmh" | "ms";
export type TempUnit = "c" | "f";
export type HeightUnit = "m" | "ft";
export type DistanceUnit = "nm" | "mi" | "km";
export type VerdictLevel = "GO" | "MARGINAL" | "NO_GO";
export type TidePreference =
  | "any"
  | "rising_flood"
  | "falling_ebb"
  | "around_high_water"
  | "avoid_low_water";

export interface IdealConditions {
  min_wind_kn: number;
  max_wind_kn: number;
  hard_max_wind_kn: number;
  hard_max_gust_kn: number;
  avoid_wind_directions: string[];
  min_air_temp_c: number;
  max_air_temp_c: number;
  use_apparent_temp: boolean;
  min_sea_temp_c: number;
  max_wave_height_m: number;
  max_swell_height_m: number;
  tide_preference: TidePreference;
  min_tide_height_m: number | null;
  warn_wind_against_tide: boolean;
}

export interface UserProfile {
  uid: string;
  display_name: string;
  unit_system: UnitSystem;
  default_session_hours: number;
  ideal_conditions: IdealConditions;
}

export interface SailingLocation {
  id: string;
  name: string;
  latitude: number;
  longitude: number;
  locale_key: string;
  timezone: string;
  is_coastal: boolean;
  nearest_station_id: string | null;
  nearest_station_name: string | null;
  station_distance_km: number | null;
}

export interface LocaleSearchResult {
  name: string;
  region: string;
  country_code: string;
  latitude: number;
  longitude: number;
  timezone: string;
  estimated_coastal: boolean;
  curated: boolean;
}

export interface HourlyAssessmentPoint {
  hour_offset: number;
  time_utc: string;
  hour_score: number;
  wind_speed_kn: number;
  wind_gusts_kn: number;
  wind_direction_deg: number;
  wind_compass: string;
  beaufort_force: number;
  air_temp_c: number;
  apparent_temp_c: number;
  sea_temp_c: number | null;
  wave_height_m: number | null;
  swell_height_m: number | null;
  precipitation_mm: number;
  precipitation_probability_pct: number;
  visibility_km: number;
  is_day: boolean;
  tide_height_m: number | null;
  tide_state: string;
  tide_rate_m_per_hr: number | null;
  wind_against_tide_risk: boolean;
  issues: string[];
}

export interface EvolutionAlert {
  severity: "info" | "warning" | "hazard";
  category: string;
  hour_offset: number;
  title: string;
  detail: string;
}

export interface TidalEvent {
  event_type: "HighWater" | "LowWater";
  date_time: string;
  height_m: number | null;
  is_approximate_time: boolean;
  is_approximate_height: boolean;
}

export interface AlternativeWindow {
  start_iso_utc: string;
  end_iso_utc: string;
  score: number;
  verdict: VerdictLevel;
  summary: string;
}

export interface CacheMetadata {
  weather_cache_hit: boolean;
  marine_cache_hit: boolean | null;
  tide_cache_hit: boolean | null;
  weather_fetched_at: string | null;
  tide_fetched_at: string | null;
  stale_fallback: boolean;
  data_degraded_notes: string[];
}

export interface SessionVerdict {
  location_id: string;
  location_name: string;
  is_coastal: boolean;
  nearest_station_name: string | null;
  session_start_utc: string;
  session_end_utc: string;
  duration_hours: number;
  unit_system: UnitSystem;
  verdict: VerdictLevel;
  score: number;
  summary: string;
  component_scores: Record<string, number>;
  hourly_series: HourlyAssessmentPoint[];
  tidal_events_in_window: TidalEvent[];
  evolution_alerts: EvolutionAlert[];
  safety_flags: string[];
  best_alternative_window: AlternativeWindow | null;
  cache_metadata: CacheMetadata;
  attribution: string;
}

export interface AssessmentBatchResponse {
  unit_system: UnitSystem;
  generated_at_utc: string;
  verdicts: SessionVerdict[];
}

export interface PendingConfirmation {
  confirmation_id: string;
  tool_name: string;
  action_title: string;
  hint: string;
  risk_level: "medium" | "high";
  payload: Record<string, unknown>;
}

export interface AgentChatResponse {
  session_id: string;
  reply: string;
  trace_id: string;
  model_routing_summary: Record<string, string>;
  verdicts: SessionVerdict[];
  pending_confirmation: PendingConfirmation | null;
  guardrail_triggered: boolean;
}
