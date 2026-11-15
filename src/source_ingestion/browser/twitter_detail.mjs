/** Built-in-browser helpers. Inject an initialized tab; never bootstrap a plugin
 * from a versioned disk path or fetch source text through HTTP. */
export const statusId = url => String(url || "").match(/\/status\/(\d+)/)?.[1] ?? null;
const opening = text => String(text || "").replace(/\s+/g, " ").trim()
  .replace(/\s+([,.;:!?…’”])/g, "$1")
  .replace(/(?:…|\.\.\.)$/, "").slice(0, 100);

export function verification(record, detail) {
  const id = statusId(record.url);
  const prefix = opening(record.mainText || record.mainTextVisible || record.text || "");
  const idMatches = Boolean(id && detail?.id === id && statusId(detail.resolvedUrl) === id);
  // A blank list card has no opening text to compare. In that case the exact
  // status ID and the detail-page body (including an explicitly empty body)
  // are the available identity/completeness evidence.
  const openingMatches = !prefix || opening(detail?.mainText).startsWith(prefix);
  const expanded = detail?.truncated === false;
  const status = idMatches && openingMatches && expanded && detail.datetime ? "verified" : "unresolved";
  return { status, basis: "browser_detail", matched_id: idMatches ? id : null,
    opening_matches: openingMatches, opening_text_present: Boolean(prefix), expanded,
    reason: status === "verified" ? "" : !idMatches ? "Requested status ID not present on the detail page" : !openingMatches ? "Opening text missing or does not match the card" : !expanded ? "Post text remains collapsed" : "Publication timestamp missing" };
}

export async function readPost(tab, url) {
  return tab.playwright.evaluate(expectedUrl => {
    const expected = new URL(expectedUrl);
    const wanted = expected.pathname.match(/\/status\/(\d+)/)?.[1];
    const author = expected.pathname.split("/")[1].toLowerCase();
    const idOf = value => String(value || "").match(/\/status\/(\d+)/)?.[1];
    const articles = [...document.querySelectorAll("main article")];
    const article = articles.find(node => {
      const authorNode = node.querySelector('[data-testid="User-Name"] a[href]');
      const handle = authorNode?.getAttribute("href")?.split("/")[1]?.toLowerCase();
      return handle === author && [...node.querySelectorAll("a[href] time")].some(t => idOf(t.closest("a").getAttribute("href")) === wanted);
    });
    if (!article) return null;
    const texts = [...article.querySelectorAll('[data-testid="tweetText"]')].map(n => n.innerText);
    const timestamp = [...article.querySelectorAll("a[href] time")].find(t => idOf(t.closest("a").getAttribute("href")) === wanted);
    const statusLinks = [...article.querySelectorAll('a[href*="/status/"]')]
      .map(a => {
        const parsed = new URL(a.getAttribute("href"), location.origin);
        const match = parsed.pathname.match(/^(\/[^/]+\/status\/\d+)(?:\/|$)/);
        return match ? new URL(match[1], location.origin).href : null;
      })
      .filter((url, index, urls) => url && urls.indexOf(url) === index);
    const quoteUrl = statusLinks.find(u => idOf(u) !== wanted) || null;
    const controls = [...article.querySelectorAll('button, [role="button"], [data-testid="tweet-text-show-more-link"]')];
    return { id: wanted, resolvedUrl: location.href, datetime: timestamp?.getAttribute("datetime") || null,
      mainText: texts[0] || "", quoteText: texts.slice(1).join("\n\n"), quoteUrl,
      truncated: controls.some(n => n.innerText?.trim() === "Show more"),
      imageUrls: [...article.querySelectorAll('[data-testid="tweetPhoto"] img')].map(n => n.getAttribute("src")).filter(Boolean),
      detailRenderedText: article.innerText };
  }, url);
}

export async function capturePost(tab, record, { attempts = 3, followQuote = true } = {}) {
  if (!statusId(record.url)) throw new Error("Expected a Twitter/X status URL");
  let detail = null, evidence = null;
  const expectedId = statusId(record.url);
  const expectedOpening = opening(record.mainText || record.mainTextVisible || record.text || "");
  for (let attempt = 0; attempt < attempts; attempt++) {
    try {
      if (await tab.url() !== record.url) await tab.goto(record.url);
      else if (attempt) await tab.reload();
      // X's SPA can update the address bar before replacing the prior page's
      // article. Poll the exact status until both its ID and card opening text
      // match; a DOM snapshot alone can still describe the previous post.
      for (let settle = 0; settle < 8; settle++) {
        await tab.playwright.domSnapshot();
        detail = await readPost(tab, record.url);
        const exactStatus = detail?.id === expectedId && statusId(detail?.resolvedUrl) === expectedId;
        const openingMatches = !expectedOpening || opening(detail?.mainText).startsWith(expectedOpening);
        if (exactStatus && openingMatches) break;
        if (settle < 7) await tab.playwright.waitForTimeout(500);
      }
      // Scope expansion to the target article; never click a sidebar's Show more.
      if (detail?.id === expectedId && statusId(detail?.resolvedUrl) === expectedId) {
        const path = new URL(record.url).pathname;
        for (let expansion = 0; expansion < 4 && detail?.truncated; expansion++) {
          const target = tab.playwright.locator("article").filter({ has: tab.playwright.locator(`a[href="${path}"] time`) });
          const more = target.getByText("Show more", { exact: true });
          if (await more.count() !== 1) break;
          await more.click();
          await tab.playwright.domSnapshot();
          detail = await readPost(tab, record.url);
        }
      }
      evidence = verification(record, detail);
      if (evidence.status === "verified") break;
    } catch (error) {
      evidence = { status: "unresolved", basis: "browser_detail", reason: String(error) };
    }
  }
  const acceptedIdentity = detail?.id === statusId(record.url) && statusId(detail?.resolvedUrl) === statusId(record.url);
  const result = { ...record, verification: evidence || { status: "unresolved", reason: "No detail attempts" }, detailCapturedAt: new Date().toISOString() };
  if (acceptedIdentity) {
    Object.assign(result, { fullText: detail.mainText, datetime: detail.datetime || record.datetime,
      fullQuoteText: detail.quoteText, quoteUrl: detail.quoteUrl, imageUrls: detail.imageUrls,
      detailRenderedText: detail.detailRenderedText });
    if (followQuote && detail.quoteUrl) {
      const quoted = await capturePost(tab, { url: detail.quoteUrl, mainText: detail.quoteText }, { attempts, followQuote: false });
      result.quoteVerification = quoted.verification;
      if (quoted.verification.status === "verified") result.fullQuoteText = quoted.fullText;
      result.quotedCapture = quoted;
    } else {
      result.quoteVerification = { status: detail.quoteUrl || detail.quoteText ? "unresolved" : "verified_none" };
    }
  }
  return result;
}

export async function captureDetails({ tab, records, start = 0, limit = records.length, checkpoint = async () => {} }) {
  const results = [];
  for (const record of records.slice(start, start + limit)) {
    results.push(await capturePost(tab, record));
    await checkpoint(results); // Caller writes JSON atomically through filesystem tools.
  }
  return results;
}
