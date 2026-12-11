import { describe, expect, it } from "vitest";
import type { OnlineSubtitleItem } from "./api";
import { extractFansubGroup, groupOnlineSubtitles } from "./subtitleGroups";

function item(name: string, episode: number | null = null, note = ""): OnlineSubtitleItem {
  return {
    id: name,
    source: "jimaku",
    name,
    url: `https://jimaku.cc/files/${encodeURIComponent(name)}`,
    format: name.endsWith(".ass") ? "ass" : "srt",
    language: "ja",
    size: 40000,
    episode,
    note,
  };
}

describe("extractFansubGroup", () => {
  it("extracts square and CJK bracketed fansub names", () => {
    expect(
      extractFansubGroup("[kamigami] Gochuumon wa Usagi Desu ka S2 - 01 [1080p][JPN].ass"),
    ).toBe("kamigami");
    expect(extractFansubGroup("【澄空学园】葬送的芙莉莲 01.ass")).toBe("澄空学园");
  });

  it("ignores non-group tags such as episode numbers or resolutions", () => {
    expect(extractFansubGroup("[01] Show.srt")).toBeNull();
    expect(extractFansubGroup("[1080p] Show.srt")).toBeNull();
    expect(extractFansubGroup("Is the Order a Rabbit II.S01E01.WEBRip.ja[cc].srt")).toBeNull();
    expect(extractFansubGroup("[1080p][VCB-Studio] Show - 01.ass")).toBe("VCB-Studio");
    expect(extractFansubGroup("[JP][kamigami] Show - 01.ass")).toBe("kamigami");
  });
});

describe("groupOnlineSubtitles", () => {
  it("groups fansubbed items by tag and multi-episode unbracketed packs by release pattern", () => {
    const groups = groupOnlineSubtitles(
      [
        item("[kamigami] Gochuumon wa Usagi Desu ka S2 - 02 [1080p][JPN].ass", 2),
        item("[kamigami] Gochuumon wa Usagi Desu ka S2 - 01 [1080p][JPN].ass", 1),
        item("Gochuumon wa Usagi Desuka？？ [02].ja.srt", 2),
        item("Gochuumon wa Usagi Desuka？？ [01].ja.srt", 1),
        item("Is the Order a Rabbit II.S01E01.WEBRip.ja[cc].srt", 1),
        item("Is the Order a Rabbit II.S01E02.WEBRip.ja[cc].srt", 2),
        item("random_single_file.srt", null),
      ],
      "其他",
    );

    expect(groups.map((g) => [g.label, g.items.length])).toEqual([
      ["kamigami", 2],
      ["Gochuumon wa Usagi Desuka？？", 2],
      ["Is the Order a Rabbit II WEBRip", 2],
      ["其他", 1],
    ]);
    expect(groups[0].items.map((i) => i.episode)).toEqual([1, 2]);
  });

  it("splits a fansub group into language variants when episodes repeat", () => {
    const groups = groupOnlineSubtitles(
      [
        item(
          "[Nekomoe kissaten&VCB-Studio] Mushoku Tensei [01][Ma10p_1080p][x265_flac][CHS].ass",
          1,
        ),
        item(
          "[Nekomoe kissaten&VCB-Studio] Mushoku Tensei [01][Ma10p_1080p][x265_flac][CHS, JPN].ass",
          1,
        ),
        item(
          "[Nekomoe kissaten&VCB-Studio] Mushoku Tensei [02][Ma10p_1080p][x265_flac][CHS].ass",
          2,
        ),
        item(
          "[Nekomoe kissaten&VCB-Studio] Mushoku Tensei [02][Ma10p_1080p][x265_flac][CHS, JPN].ass",
          2,
        ),
      ],
      "其他",
      "main",
    );

    expect(groups.map((g) => [g.label, g.items.length])).toEqual([
      ["Nekomoe kissaten&VCB-Studio · [CHS, JPN]", 2],
      ["Nekomoe kissaten&VCB-Studio · [CHS]", 2],
    ]);
  });
});
