import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";

import { tr } from "../language";
import { withKeys } from "./Keys";
import { Note } from "./Notes";
import { Tip } from "./Tip";

interface HelpProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onGuide: () => void;
}

export function Help({ open, onOpenChange, onGuide }: HelpProps) {
  const rows = [
    [
      tr("[J] / [↓]，[K] / [↑]", "[J] / [↓], [K] / [↑]"),
      tr("下一句，上一句", "Next line, previous line"),
    ],
    [
      tr("[空格]", "[Space]"),
      tr(
        "从头重播这一句；再点一下选中的那句也一样",
        "Replay this line from the start; clicking the selected line again does the same",
      ),
    ],
    ["[Enter]", tr("接受模型置信度最高的预测", "Accept the machine's top guess")],
    [
      "[1] – [9]",
      tr(
        "标成底部角色栏里对应的目标角色",
        "Label as the matching target character in the bottom bar",
      ),
    ],
    [
      "[Shift] + [1] – [9]",
      tr(
        "同一个目标角色，但质量低：背景音太重或有人同时出声。不拿来认人，也不导出",
        "The same target character, but low quality: too much background sound or someone talking at the same time. Not used to recognize anyone, left out on export",
      ),
    ],
    [
      "[Q]",
      tr(
        "不是目标：这句不是任何一个目标角色说的",
        "Not a target: the line is not said by any target character",
      ),
    ],
    [
      "[X]",
      tr(
        "忽略本条：无法判断说话人时移入「已忽略」；不参与训练，也不导出",
        "Ignore line: you cannot tell who it is, so set it aside under Ignored; not trained on, not exported",
      ),
    ],
    [
      "[N]",
      tr(
        "标成一个新的目标角色，名字以后再起；有画面时接着截头像",
        "Label as a new target character, to be named later; with video, crop an avatar next",
      ),
    ],
    [
      "[Backspace]",
      tr(
        "清除当前片段标签，恢复模型预测（[Z] 为撤销上一步操作，不一定等于清除标签）",
        "Clear this line's label and go back to the machine's guess ([Z] undoes the last step, which is not always the same)",
      ),
    ],
    ["[R]", tr("试听模型最可能角色的参考音频", "Hear a reference line of the machine's top guess")],
    [
      "[L]",
      tr(
        "上下文扩展：在关闭、前后各 5 秒、15 秒之间切换，切换片段时保持",
        "More context: step through none, 5 seconds on each side, and 15. It stays when you move to another line",
      ),
    ],
    [
      "[T]",
      tr(
        "精修当前片段：拖动波形微调起止时间，也可修改导出文本",
        "Trim the current line: drag the waveform to adjust start and end times, or edit the exported text",
      ),
    ],
    [
      "[Z]",
      tr(
        "撤销上一步（可连续撤销）。如需单独撤销更早步骤，请点击「撤销」旁边的历史按钮",
        "Undo the last step (you can keep going back). For an earlier step, use the history button next to Undo",
      ),
    ],
    [
      "[F]",
      tr(
        "场景视图中仅看待处理片段，再按一次恢复先前筛选",
        "In the Scenes view, show only what needs work; press again to go back to your ticks",
      ),
    ],
    [
      tr("角色视图里 [Shift]+[Enter]", "[Shift]+[Enter] in Characters"),
      tr(
        "批量确认模型归属给该角色且尚未确认的全部片段",
        "Confirm all lines the machine gave this character that no one has confirmed yet",
      ),
    ],
    [
      tr("角色视图里 [P]", "[P] in Characters"),
      tr("按置信度从低到高连续播放", "Play one after another, least sure first"),
    ],
    [
      "[G] / [S] / [O] / [E]",
      tr("切到分组 / 场景 / 角色 / 导出", "Go to Groups / Scenes / Characters / Export"),
    ],
    [
      tr("截头像时 [Enter] / [Esc]", "[Enter] / [Esc] when cropping"),
      tr("保存 / 放弃", "Save / cancel"),
    ],
  ];
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <Tip text={tr("全部快捷键", "All shortcuts")}>
        <PopoverTrigger
          render={
            <Button
              variant="ghost"
              size="sm"
              className="flex-none"
              aria-label={tr("全部快捷键", "All shortcuts")}
            />
          }
        >
          <Kbd>?</Kbd>
        </PopoverTrigger>
      </Tip>
      <PopoverContent
        side="bottom"
        align="end"
        sideOffset={6}
        finalFocus={false}
        className="flex max-h-[min(82vh,var(--available-height))] w-[min(38rem,calc(100vw-2rem))] flex-col overflow-hidden"
      >
        <div className="border-b px-4 py-2.5">
          <PopoverTitle>{tr("快捷键", "Keyboard shortcuts")}</PopoverTitle>
        </div>
        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
          <table className="w-full border-collapse text-[13px]">
            <tbody>
              {rows.map(([k, v]) => (
                <tr key={k}>
                  <td className="w-[170px] border-t px-1 py-[5px] text-muted-foreground first:border-t-0">
                    {withKeys(k)}
                  </td>
                  <td className="border-t px-1 py-[5px]">{withKeys(v)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="flex flex-col gap-2">
            <Note>
              {tr(
                "每次标注都会立即保存并重新训练模型。标注、精修、新建、重命名和合并角色均支持撤销；头像与目标角色开关不属于标注记录，直接修改即可。",
                "Every label is saved at once and retrains the machine. Labeling, trimming, making, renaming and merging characters can all be undone; avatars and target settings are not labels, just change them back.",
              )}
            </Note>
            <Note>
              <Button
                variant="ghost"
                size="sm"
                className="h-auto justify-start py-1 text-left whitespace-normal"
                onClick={onGuide}
              >
                {tr(
                  "再走一遍指南：主要界面和基础操作",
                  "Run the walk-through again: the main parts and the basic steps",
                )}
              </Button>
            </Note>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
