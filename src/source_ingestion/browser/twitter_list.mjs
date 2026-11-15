/** List inventory is preview evidence. Follow with captureDetails for full text. */
import { statusId } from "./twitter_detail.mjs";

export async function readCards(tab) {
  return tab.playwright.evaluate(() => [...document.querySelectorAll("main article")].map(article => {
    const time = article.querySelector("time");
    const href = time?.closest("a")?.getAttribute("href");
    const texts = [...article.querySelectorAll('[data-testid="tweetText"]')].map(n => n.innerText);
    return { url: href ? new URL(href, location.origin).href : null,
      datetime: time?.getAttribute("datetime") || null, mainText: texts[0] || "",
      quoteText: texts.slice(1).join("\n\n"),
      imageUrls: [...article.querySelectorAll('[data-testid="tweetPhoto"] img')].map(n => n.getAttribute("src")).filter(Boolean),
      verification: { status: "unresolved", reason: "List-card preview; detail page must be verified" } };
  }));
}

export async function captureList({ tab, url, cutoff, through, scroll, checkpoint = async () => {}, maxSteps = 120, excludeAuthors = [] }) {
  const lower = Date.parse(cutoff), upper = Date.parse(through);
  if (!Number.isFinite(lower) || !Number.isFinite(upper) || lower >= upper) throw new Error("Explicit valid cutoff/through required");
  if (maxSteps > 1 && typeof scroll !== "function") throw new Error("Supply the current runtime's supported scroll callback");
  const excluded = new Set(excludeAuthors.map(a => a.toLowerCase().replace(/^@/, "")));
  const records = new Map();
  let stalls = 0, crossed = false, reason = "Step limit reached";
  if (await tab.url() !== url) await tab.goto(url);
  for (let step = 0; step < maxSteps; step++) {
    await tab.playwright.domSnapshot();
    const cards = await readCards(tab);
    let added = 0;
    for (const card of cards) {
      const id = statusId(card.url), instant = Date.parse(card.datetime);
      if (!id || !Number.isFinite(instant)) continue;
      if (instant <= lower) crossed = true;
      if (instant <= lower || instant > upper) continue;
      const author = new URL(card.url).pathname.split("/")[1];
      if (excluded.has(author.toLowerCase())) continue;
      const previous = records.get(id);
      if (!previous) added++;
      if (!previous || card.mainText.length > previous.mainText.length) records.set(id, { ...card, id, author });
    }
    stalls = added ? 0 : stalls + 1;
    await checkpoint([...records.values()]);
    // Reaching an older/pinned card is evidence, not proof of exhaustive coverage.
    if (stalls >= 3) { reason = "List stopped yielding new records"; break; }
    if (step + 1 < maxSteps) await scroll(tab);
  }
  return { cutoff, through, sourceUrl: url, records: [...records.values()], coverage: "partial",
    coverage_note: `${reason}; cutoff crossed: ${crossed}. Feed completeness needs review.` };
}
