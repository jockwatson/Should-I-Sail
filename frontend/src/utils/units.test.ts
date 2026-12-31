import { describe, expect, it } from "vitest";
import { convertHeight, convertTemp, convertWind, formatTemp, formatWind } from "./units";

describe("unit conversions", () => {
  it("converts knots accurately across traditional, imperial, and metric", () => {
    expect(convertWind(10, "traditional")).toBe(10);
    expect(convertWind(10, "imperial")).toBeCloseTo(11.5, 1);
    expect(convertWind(10, "metric")).toBeCloseTo(18.5, 1);
    expect(formatWind(12, "traditional")).toBe("12.0 kn");
  });

  it("converts temperatures and heights accurately", () => {
    expect(convertTemp(20, "imperial")).toBe(68);
    expect(formatTemp(15, "metric")).toBe("15.0°C");
    expect(convertHeight(2, "imperial")).toBeCloseTo(6.56, 2);
  });
});
