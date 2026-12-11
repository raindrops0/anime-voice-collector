import { describe, expect, test } from "vitest";
import { batchRows, extractConflictChips, namePrefix, type Pairs } from "./batch";

const pairs: Pairs = {
  episodes: [
    { number: 1, videos: ["D:/s2/S02E01 [x265].mkv"], subtitles: ["D:/sub/- 01.ass"] },
    {
      number: 2,
      videos: ["D:/s2/S02E02 [AV1].mkv", "D:/s2/S02E02 [x265].mkv"],
      subtitles: ["D:/sub/- 02.ass"],
    },
    { number: 3, videos: ["D:/s2/S02E03 [x265].mkv"], subtitles: [] },
  ],
  no_number: [],
};
const none = { videos: "", subtitles: "", display_subtitles: "", vocals: "" };

describe("batchRows", () => {
  test("names each episode and prioritizes existing/unfinished before file conflicts", () => {
    const rows = batchRows(pairs, "usagi-s2-ep", none, {
      imported: new Set(["usagi-s2-ep01"]),
      unfinished: new Set(["usagi-s2-ep02"]),
      queued: new Set(),
    });
    expect(rows.map((r) => r.name)).toEqual(["usagi-s2-ep01", "usagi-s2-ep02", "usagi-s2-ep03"]);
    expect(rows.map((r) => r.status)).toEqual(["imported", "unfinished", "missing_subtitles"]);
    expect(rows[0].problem).toBe("已导入");
    expect(rows[1].problem).toMatch(/未完成/);
    expect(rows[2].problem).toBe("缺少主字幕");
  });

  test("shows matched videos even before a subtitle folder is picked", () => {
    const videoOnly: Pairs = {
      episodes: [{ number: 1, videos: ["D:/s1/ep01.mkv"], subtitles: [] }],
      no_number: [],
    };
    const rows = batchRows(videoOnly, "ep", none, new Set(), { hasSubtitlesFolder: false });
    expect(rows[0].video).toBe("D:/s1/ep01.mkv");
    expect(rows[0].status).toBe("missing_subtitles");
    expect(rows[0].problem).toBe("待选择主字幕文件夹");
  });

  test("a filter keeps one of two encodes", () => {
    const rows = batchRows(pairs, "ep", { ...none, videos: "X265" }, new Set());
    expect(rows[1].video).toBe("D:/s2/S02E02 [x265].mkv");
    expect(rows[1].problem).toBeNull();
  });

  test("extractConflictChips extracts differing version tags from remaining episodes", () => {
    const dupSubs: Pairs = {
      episodes: [
        {
          number: 1,
          videos: ["D:/s1/01.mkv"],
          subtitles: [
            "D:/sub/[Group] Show [01][CHS].ass",
            "D:/sub/[Group] Show [01][CHS, JPN].ass",
          ],
        },
        {
          number: 2,
          videos: ["D:/s1/02.mkv"],
          subtitles: [
            "D:/sub/[Group] Show [02][CHS].ass",
            "D:/sub/[Group] Show [02][CHS, JPN].ass",
          ],
        },
      ],
      no_number: [],
    };
    const chips = extractConflictChips(dupSubs, "subtitles", "ep", new Set(["ep01"]));
    expect(chips).toEqual(["[CHS, JPN]", "[CHS]"]);
  });

  test("multi-token conflict chips without spaces still narrow to the matching candidate", () => {
    const dupMulti: Pairs = {
      episodes: [
        {
          number: 1,
          videos: ["D:/s1/01.mkv"],
          subtitles: [
            "D:/sub/[Group] Show [01][1080p][CHS].ass",
            "D:/sub/[Group] Show [01][720p][CHT].ass",
          ],
        },
      ],
      no_number: [],
    };
    const chips = extractConflictChips(dupMulti, "subtitles", "ep", new Set());
    expect(chips.length).toBe(2);
    for (const chip of chips) {
      const rows = batchRows(dupMulti, "ep", { ...none, subtitles: chip }, new Set());
      expect(rows[0].status).toBe("ready");
      expect(rows[0].subtitles).not.toBeNull();
    }
  });

  test("refuses a name the folder rules do not allow", () => {
    expect(batchRows(pairs, "my show ", none, new Set())[0].problem).toMatch(/仅支持英文字母/);
  });
});

test("namePrefix follows the latest episode name", () => {
  expect(namePrefix(["ep01", "usagi-s3-ep12"])).toBe("usagi-s3-ep");
  expect(namePrefix(["final"])).toBe("ep");
  expect(namePrefix([])).toBe("ep");
});
