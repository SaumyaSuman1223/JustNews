import { expect, test } from "@playwright/test";
import { FIT_QUERY, fitSheet } from "../lib/fitSheet";

/**
 * A page of Aquila fills the window and cuts nothing. This suite has no live
 * API behind it, so the page is a stand-in: the reader's own markup and
 * styles round stories longer than most real ones.
 */
const HEADLINE = "A headline that runs on well past the length most editors would ever allow it to";
const STANDFIRST =
  "A standfirst as long as the paper ever stores, which is two hundred characters or so, and " +
  "which has to be read to its end rather than trail off behind the edge of the sheet of paper.";

function story(className: string, tag: string): string {
  return `<div class="${className}"><span class="halftone ${className}-image"><img alt=""></span>
    <div class="${className}-text"><${tag} class="${className}-headline">${HEADLINE}</${tag}>
    <p class="${className}-deck">${STANDFIRST}</p><p class="paper__byline">Publisher</p></div></div>`;
}

const PAGE = `<div class="reader"><div class="aquila"><div class="aquila__stage">
  <div class="aquila__book"><div class="aquila__page"><div class="aquila__sheet"><article class="paper">
    <header class="paper__sectionhead"><h2>Politics</h2></header>
    <div class="paper__body">${story("paper__lead", "h2")}
      <section class="paper__highlights"><div class="paper__columns" data-stories="5">
        ${story("paper__column", "h3").repeat(5)}</div></section>
    </div></article></div></div></div>
  <nav class="aquila__controls"></nav></div></div></div>`;

for (const [width, height] of [
  [1917, 840],
  [1366, 641],
  [1024, 700],
  [768, 1024],
  [2560, 1300],
] as const) {
  test(`a page of Aquila fits a ${width}x${height} window whole`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.goto("/en/aquila");
    const result = await page.evaluate(
      ([html, fit, query]) => {
        document.body.innerHTML = html;
        const box = document.querySelector<HTMLElement>(".aquila__page")!;
        const run = new Function(`return (${fit})`)() as typeof fitSheet;
        run(box, query);
        const edge = box.getBoundingClientRect();
        const sheet = box.firstElementChild!.getBoundingClientRect();
        const cut = [...box.querySelectorAll("h2, h3, p")].filter((element) => {
          const place = element.getBoundingClientRect();
          return (
            place.width > 0 &&
            (place.bottom > edge.bottom + 1 || place.right > edge.right + 1 || place.top < edge.top)
          );
        });
        return {
          cut: cut.length,
          stories: [...box.querySelectorAll("h3")].filter((h) => h.offsetHeight > 0).length,
          gap: [Math.abs(sheet.width - innerWidth), Math.abs(sheet.height - edge.height)],
          scrolls: document.documentElement.scrollHeight > innerHeight,
        };
      },
      [PAGE, fitSheet.toString(), FIT_QUERY] as const,
    );
    expect(result.cut).toBe(0);
    expect(result.stories).toBe(5);
    expect(Math.max(...result.gap)).toBeLessThan(1.5);
    expect(result.scrolls).toBe(false);
  });
}
