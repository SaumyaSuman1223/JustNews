/** From here up a page of Aquila fills the window; below it, a page scrolls. */
export const FIT_QUERY = "(min-width: 48rem) and (min-height: 30rem)";

/**
 * Makes a page of the paper fill its box exactly, with nothing cut off.
 *
 * The page is laid out at some width and scaled to the box's. A narrow layout
 * means large type, and past some point its words no longer fit the height.
 * This finds the narrowest one whose words all do, so the type is as large as
 * the window allows. The pictures then take whatever height is left
 * (globals.css), so the page ends where the window does.
 *
 * In a small window that can still be too small to read. Then the lesser
 * stories give up their standfirsts, whole, and it looks again; those there
 * turns out to be room for come back.
 *
 * Runs again when the window changes, a font arrives, or a picture drops out.
 * Returns how to stop it. Everything it needs is inside it: the server also
 * prints it into the page as a script, to run before React does.
 */
export function fitSheet(box: HTMLElement, query: string): () => void {
  const NARROWEST = 960;
  const WIDEST = 3400;
  const LARGEST_SCALE = 1.7;
  const READABLE_SCALE = 0.92;
  const sheet = box.firstElementChild as HTMLElement;
  const wide = window.matchMedia(query);

  function set(width: number, height: string) {
    sheet.style.setProperty("--sheet-scale", String(box.clientWidth / width));
    sheet.style.setProperty("--sheet-width", `${width}px`);
    sheet.style.setProperty("--sheet-height", height);
  }

  function fits(width: number): boolean {
    set(width, "auto");
    return sheet.offsetHeight <= Math.floor((box.clientHeight * width) / box.clientWidth);
  }

  function narrowest(): number {
    let narrow = Math.max(NARROWEST, Math.ceil(box.clientWidth / LARGEST_SCALE));
    if (fits(narrow)) return narrow;
    let width = WIDEST;
    while (width - narrow > 6) {
      const middle = Math.round((narrow + width) / 2);
      if (fits(middle)) width = middle;
      else narrow = middle;
    }
    return width;
  }

  function fit() {
    // Zero while the page is still being streamed into place.
    if (!wide.matches || box.clientWidth === 0 || box.clientHeight === 0) return;
    sheet.removeAttribute("data-without");
    let width = narrowest();
    const standfirsts = sheet.querySelectorAll(".paper__column-deck").length;
    if (standfirsts > 0 && box.clientWidth / width < READABLE_SCALE) {
      let without = ["1", "2", "3", "4", "5", "6"];
      sheet.setAttribute("data-without", without.join(" "));
      width = narrowest();
      for (const story of [...without]) {
        const fewer = without.filter((other) => other !== story);
        sheet.setAttribute("data-without", fewer.join(" "));
        if (fits(width)) without = fewer;
      }
      sheet.setAttribute("data-without", without.join(" "));
    }
    set(width, `${(box.clientHeight * width) / box.clientWidth}px`);
  }

  fit();
  const resized = new ResizeObserver(fit);
  resized.observe(box);
  const changed = new MutationObserver(fit);
  changed.observe(sheet, { childList: true, subtree: true });
  document.fonts.addEventListener("loadingdone", fit);
  return () => {
    resized.disconnect();
    changed.disconnect();
    document.fonts.removeEventListener("loadingdone", fit);
  };
}
