import { describe, expect, it } from "vitest";

import { parseAmoUserMapping, parseSelectOptions } from "./settings-validation";

describe("parseAmoUserMapping", () => {
  it("accepts an empty mapping and normalizes valid UUID values", () => {
    expect(parseAmoUserMapping("  ")).toEqual({});
    expect(parseAmoUserMapping('{"1":"00000000-0000-4000-8000-00000000000A"}')).toEqual({
      "1": "00000000-0000-4000-8000-00000000000a",
    });
  });

  it.each([
    ["{", "некорректный JSON"],
    ["[]", "JSON-объектом"],
    ['{"1":17}', "UUID пользователя Pulse CRM"],
    ['{"1":"not-a-uuid"}', "UUID пользователя Pulse CRM"],
  ])("rejects invalid mapping %s", (value, message) => {
    expect(() => parseAmoUserMapping(value)).toThrow(message);
  });
});

describe("parseSelectOptions", () => {
  it("splits comma/newline values, trims them and removes duplicates", () => {
    expect(parseSelectOptions("Розница, Опт\nРозница\n VIP ")).toEqual(["Розница", "Опт", "VIP"]);
  });
});
