import type { DistanceUnit, HeightUnit, TempUnit, UnitSystem, WindUnit } from "../types";

export const KN_TO_MPH = 1.15078;
export const KN_TO_KMH = 1.852;
export const KN_TO_MS = 0.514444;
export const M_TO_FT = 3.28084;
export const KM_TO_NM = 1 / 1.852;
export const KM_TO_MI = 0.621371;

export interface ResolvedUnits {
  wind: WindUnit;
  temperature: TempUnit;
  height: HeightUnit;
  distance: DistanceUnit;
  windLabel: string;
  tempLabel: string;
  heightLabel: string;
  distanceLabel: string;
}

export function resolveUnits(system: UnitSystem): ResolvedUnits {
  if (system === "imperial") {
    return {
      wind: "mph",
      temperature: "f",
      height: "ft",
      distance: "mi",
      windLabel: "mph",
      tempLabel: "°F",
      heightLabel: "ft",
      distanceLabel: "mi",
    };
  }
  if (system === "metric") {
    return {
      wind: "kmh",
      temperature: "c",
      height: "m",
      distance: "km",
      windLabel: "km/h",
      tempLabel: "°C",
      heightLabel: "m",
      distanceLabel: "km",
    };
  }
  return {
    wind: "kn",
    temperature: "c",
    height: "m",
    distance: "nm",
    windLabel: "kn",
    tempLabel: "°C",
    heightLabel: "m",
    distanceLabel: "nm",
  };
}

export function convertWind(knots: number, system: UnitSystem): number {
  const { wind } = resolveUnits(system);
  if (wind === "mph") return Number((knots * KN_TO_MPH).toFixed(1));
  if (wind === "kmh") return Number((knots * KN_TO_KMH).toFixed(1));
  if (wind === "ms") return Number((knots * KN_TO_MS).toFixed(1));
  return Number(knots.toFixed(1));
}

export function formatWind(knots: number, system: UnitSystem): string {
  const units = resolveUnits(system);
  return `${convertWind(knots, system).toFixed(1)} ${units.windLabel}`;
}

export function convertTemp(celsius: number, system: UnitSystem): number {
  const { temperature } = resolveUnits(system);
  if (temperature === "f") return Number(((celsius * 9) / 5 + 32).toFixed(1));
  return Number(celsius.toFixed(1));
}

export function formatTemp(celsius: number, system: UnitSystem): string {
  const units = resolveUnits(system);
  return `${convertTemp(celsius, system).toFixed(1)}${units.tempLabel}`;
}

export function convertHeight(metres: number, system: UnitSystem): number {
  const { height } = resolveUnits(system);
  if (height === "ft") return Number((metres * M_TO_FT).toFixed(2));
  return Number(metres.toFixed(2));
}

export function formatHeight(metres: number, system: UnitSystem): string {
  const units = resolveUnits(system);
  return `${convertHeight(metres, system).toFixed(2)} ${units.heightLabel}`;
}

export function formatTimeShort(isoUtc: string): string {
  const dt = new Date(isoUtc);
  return dt.toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "UTC",
  }) + "Z";
}

export function formatTideState(state: string): string {
  const map: Record<string, string> = {
    rising_flood: "Rising (Flood)",
    falling_ebb: "Falling (Ebb)",
    slack_high: "Slack High",
    slack_low: "Slack Low",
    unknown: "N/A",
  };
  return map[state] ?? state;
}
