import { useState } from "react";
import { Anchor, ChevronDown, ChevronUp, Compass, Database, Waves } from "lucide-react";
import type { SessionVerdict, UnitSystem } from "../types";
import {
  formatHeight,
  formatTemp,
  formatTideState,
  formatTimeShort,
  formatWind,
} from "../utils/units";
import { SessionTimelineChart } from "./SessionTimelineChart";

interface Props {
  verdict: SessionVerdict;
  unitSystem: UnitSystem;
  onAskAgent: (prompt: string) => void;
}

export function VerdictCard({ verdict, unitSystem, onAskAgent }: Props) {
  const [expanded, setExpanded] = useState(true);
  const start = verdict.hourly_series[0];
  const end = verdict.hourly_series[verdict.hourly_series.length - 1];
  const peakGust = Math.max(...verdict.hourly_series.map((p) => p.wind_gusts_kn));
  const peakWave = verdict.is_coastal
    ? Math.max(...verdict.hourly_series.map((p) => p.wave_height_m ?? 0))
    : null;

  const verdictLabel =
    verdict.verdict === "GO"
      ? "GOOD TO SAIL"
      : verdict.verdict === "MARGINAL"
        ? "MARGINAL"
        : "NO-GO";

  const cacheText = verdict.cache_metadata.weather_cache_hit
    ? "24h Cache Hit"
    : "Live Refresh";

  return (
    <article className="verdict-card" id={`verdict-card-${verdict.location_id}`}>
      <div className="card-header">
        <div>
          <h2 className="venue-name">{verdict.location_name}</h2>
          <div className="venue-sub">
            <span className="tag">
              {verdict.is_coastal ? <Waves size={12} /> : <Compass size={12} />}
              {verdict.is_coastal ? "UK Coastal" : "UK Inland"}
            </span>
            {verdict.is_coastal && verdict.nearest_station_name && (
              <span className="tag">
                <Anchor size={12} />
                UKHO: {verdict.nearest_station_name}
              </span>
            )}
            <span className="mono">
              {formatTimeShort(verdict.session_start_utc)} –{" "}
              {formatTimeShort(verdict.session_end_utc)} ({verdict.duration_hours}h)
            </span>
          </div>
        </div>
        <div className={`verdict-badge verdict-${verdict.verdict}`}>
          <span>{verdictLabel}</span>
          <span className="mono">{verdict.score}/100</span>
        </div>
      </div>

      {start && end && (
        <div className="metrics-row">
          <div className="metric-cell">
            <div className="metric-label">Wind ({start.wind_compass})</div>
            <div className="metric-value mono">
              {formatWind(start.wind_speed_kn, unitSystem)}
            </div>
            <div className="metric-delta mono">
              End {formatWind(end.wind_speed_kn, unitSystem)} · F{start.beaufort_force}
            </div>
          </div>

          <div className="metric-cell">
            <div className="metric-label">Peak Gusts</div>
            <div className="metric-value mono">{formatWind(peakGust, unitSystem)}</div>
            <div className="metric-delta mono">
              Launch {formatWind(start.wind_gusts_kn, unitSystem)}
            </div>
          </div>

          <div className="metric-cell">
            <div className="metric-label">Air Temp</div>
            <div className="metric-value mono">{formatTemp(start.air_temp_c, unitSystem)}</div>
            <div className="metric-delta mono">
              End {formatTemp(end.air_temp_c, unitSystem)}
              {verdict.is_coastal && start.sea_temp_c !== null
                ? ` · Sea ${formatTemp(start.sea_temp_c, unitSystem)}`
                : ""}
            </div>
          </div>

          {verdict.is_coastal ? (
            <div className="metric-cell">
              <div className="metric-label">Tide &amp; Waves</div>
              <div className="metric-value mono">
                {start.tide_height_m !== null
                  ? formatHeight(start.tide_height_m, unitSystem)
                  : "N/A"}
              </div>
              <div className="metric-delta">
                {formatTideState(start.tide_state)}
                {peakWave !== null && peakWave > 0
                  ? ` · ${formatHeight(peakWave, unitSystem)} wave`
                  : ""}
              </div>
            </div>
          ) : (
            <div className="metric-cell">
              <div className="metric-label">Water Mode</div>
              <div className="metric-value">Inland</div>
              <div className="metric-delta">Tides omitted</div>
            </div>
          )}
        </div>
      )}

      {verdict.evolution_alerts.length > 0 && (
        <div className="alerts-list">
          {verdict.evolution_alerts.map((alert, idx) => (
            <div key={idx} className={`alert-item alert-${alert.severity}`}>
              <strong>{alert.title}</strong>
              <span>{alert.detail}</span>
            </div>
          ))}
        </div>
      )}

      {verdict.best_alternative_window && (
        <div className="alt-window">
          <strong>Better window within 48h:</strong>{" "}
          <span className="mono">
            {formatTimeShort(verdict.best_alternative_window.start_iso_utc)}–
            {formatTimeShort(verdict.best_alternative_window.end_iso_utc)}
          </span>{" "}
          ({verdict.best_alternative_window.summary})
        </div>
      )}

      {expanded && (
        <SessionTimelineChart
          series={verdict.hourly_series}
          unitSystem={unitSystem}
          isCoastal={verdict.is_coastal}
        />
      )}

      <div className="card-footer">
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <Database size={13} />
          {cacheText}
          {verdict.cache_metadata.weather_fetched_at
            ? ` · Updated ${formatTimeShort(verdict.cache_metadata.weather_fetched_at)}`
            : ""}
        </span>
        <div style={{ display: "flex", gap: 8 }}>
          <button
            type="button"
            className="btn"
            onClick={() => setExpanded((prev) => !prev)}
          >
            {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
            {expanded ? "Hide Chart" : "Show 4h Chart"}
          </button>
          <button
            type="button"
            className="btn btn-teal"
            onClick={() =>
              onAskAgent(
                `Give me a detailed ${verdict.duration_hours}-hour sailing briefing for ${verdict.location_name}.`,
              )
            }
          >
            Ask Skipper AI
          </button>
        </div>
      </div>
    </article>
  );
}
