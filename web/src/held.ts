import { lines, tr } from "./language";

/* What loading the machine's new guesses would change in the open list: lines joining it and lines leaving it.
   Both 0 when the lines would only change places. */
export interface Held {
  join: number;
  leave: number;
}

/* The changes in a few words, after a colon, or "the order changed" when lines only change places. */
function changeText({ join, leave }: Held, added: [string, string], gone: [string, string]) {
  const what = [
    join ? tr(`${join} 句${added[0]}`, `${lines(join)} ${added[1]}`) : "",
    leave ? tr(`${leave} 句${gone[0]}`, `${lines(leave)} ${gone[1]}`) : "",
  ].filter(Boolean);
  return what.length
    ? tr(`：${what.join("，")}`, `: ${what.join(", ")}`)
    : tr("，顺序有变", "; the order changed");
}

/* The note shown when the machine has guessed again: what would change, and how to update the list. */
export function heldText(held: Held) {
  const change = changeText(held, ["待加入", "to add"], ["待移出", "to take out"]);
  return tr(
    `模型已更新预测${change}。列表暂未变动，点击「更新列表」应用最新结果。`,
    `The machine guessed again${change}. The list waits for Update list.`,
  );
}

/* The same note when Auto is on: the list has already changed. */
export function autoText(held: Held) {
  const change = changeText(held, ["已加入", "added"], ["已移出", "taken out"]);
  return tr(
    `模型已更新预测，列表已同步刷新${change}。`,
    `The machine guessed again and the list updated${change}.`,
  );
}
