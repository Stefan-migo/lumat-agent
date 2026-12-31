import { describe, expect, it } from "vitest";
import * as stories from "./CostHistoryCard.stories";

describe("CostHistoryCard stories (F4.2, S7-S13)", () => {
  it("publishes the main card states for visual review", () => {
    for (const name of ["Data", "Week", "Year", "Empty", "Error", "PartialCoverage", "Loading"]) {
      expect((stories as Record<string, unknown>)[name], name).toBeDefined();
    }
  });
});
