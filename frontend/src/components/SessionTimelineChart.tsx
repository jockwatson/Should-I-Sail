import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { HourlyAssessmentPoint, UnitSystem } from "../types";
import {
  convertHeight,
  convertTemp,
  convertWind,
  formatTimeShort,
  resolveUnits,
} from "../utils/units";

interface Props {
  series: HourlyAssessmentPoint[];
  unitSystem: UnitSystem;
  isCoastal: boolean;
}

export function SessionTimelineChart({ series, unitSystem, isCoastal }: Props) {
  const units = resolveUnits(unitSystem);

  const chartData = series.map((pt) => ({
    label: `+${pt.hour_offset}h (${formatTimeShort(pt.time_utc)})`,
    wind: convertWind(pt.wind_speed_kn, unitSystem),
    gusts: convertWind(pt.wind_gusts_kn, unitSystem),
    temp: convertTemp(pt.air_temp_c, unitSystem),
    tide:
      isCoastal && pt.tide_height_m !== null
        ? convertHeight(pt.tide_height_m, unitSystem)
        : null,
  }));

  return (
    <div className="chart-box">
      <div className="chart-caption">
        <span>
          Session Evolution: Wind &amp; Gusts ({units.windLabel}) · Air Temp ({units.tempLabel})
          {isCoastal ? ` · Tide (${units.heightLabel})` : ""}
        </span>
      </div>
      <div style={{ width: "100%", height: 210 }}>
        <ResponsiveContainer>
          <ComposedChart data={chartData} margin={{ top: 8, right: 8, left: -16, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
            <XAxis dataKey="label" tick={{ fontSize: 11, fill: "#475b73" }} />
            <YAxis yAxisId="left" tick={{ fontSize: 11, fill: "#475b73" }} />
            {isCoastal && (
              <YAxis
                yAxisId="right"
                orientation="right"
                tick={{ fontSize: 11, fill: "#0e7490" }}
              />
            )}
            <Tooltip
              contentStyle={{
                borderRadius: 8,
                border: "1px solid #d6e0ea",
                fontSize: 12,
              }}
            />
            <Area
              yAxisId="left"
              type="monotone"
              dataKey="gusts"
              name={`Gusts (${units.windLabel})`}
              fill="#e0f2fe"
              stroke="#0284c7"
              strokeWidth={1.5}
              strokeDasharray="4 2"
            />
            <Line
              yAxisId="left"
              type="monotone"
              dataKey="wind"
              name={`Wind (${units.windLabel})`}
              stroke="#0c2340"
              strokeWidth={2.4}
              dot={{ r: 3 }}
            />
            <Line
              yAxisId="left"
              type="monotone"
              dataKey="temp"
              name={`Air Temp (${units.tempLabel})`}
              stroke="#b45309"
              strokeWidth={1.8}
              dot={false}
            />
            {isCoastal && (
              <Line
                yAxisId="right"
                type="monotone"
                dataKey="tide"
                name={`Tide (${units.heightLabel})`}
                stroke="#0f766e"
                strokeWidth={2}
                dot={{ r: 2.5 }}
                connectNulls
              />
            )}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
