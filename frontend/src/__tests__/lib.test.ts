import { describe, expect, it } from "vitest";
import { buildQuery, readCookie } from "@/lib/api";
import { fmtMoney, parseMinor, titleCase } from "@/lib/format";

describe("fmtMoney", () => {
  it("formats minor units without floating point drift", () => {
    expect(fmtMoney(123456, "KES")).toBe("KES 1,234.56");
    expect(fmtMoney(5, "KES")).toBe("KES 0.05");
    expect(fmtMoney(-2500, "KES")).toBe("-KES 25.00");
    expect(fmtMoney(0, "USD")).toBe("USD 0.00");
    expect(fmtMoney(1000000000, "KES")).toBe("KES 10,000,000.00");
  });
  it("handles zero-decimal currencies", () => {
    expect(fmtMoney(1500, "JPY")).toBe("JPY 1,500");
  });
});

describe("parseMinor", () => {
  it("parses valid input", () => {
    expect(parseMinor("1,234.50")).toBe(123450);
    expect(parseMinor("10")).toBe(1000);
    expect(parseMinor("0.1")).toBe(10);
    expect(parseMinor("19.99")).toBe(1999);
  });
  it("rejects invalid input", () => {
    expect(parseMinor("abc")).toBeNull();
    expect(parseMinor("1.234")).toBeNull();
    expect(parseMinor("-5")).toBeNull();
    expect(parseMinor("")).toBeNull();
    expect(parseMinor("12.5", "JPY")).toBeNull();
  });
});

describe("api helpers", () => {
  it("reads cookies", () => {
    expect(readCookie("csrf_token", "a=1; csrf_token=abc%20d; b=2")).toBe("abc d");
    expect(readCookie("missing", "a=1")).toBe("");
  });
  it("builds queries and drops empty values", () => {
    expect(buildQuery({ a: 1, b: "", c: undefined, d: "x y" })).toBe("?a=1&d=x+y");
    expect(buildQuery()).toBe("");
  });
  it("title-cases snake case", () => {
    expect(titleCase("amount_mismatch")).toBe("Amount Mismatch");
  });
});
