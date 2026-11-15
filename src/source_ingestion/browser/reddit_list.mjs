/** Capture Reddit new-feed cards using an already initialized built-in-browser tab. */

function sourceAssetId(url) {
  try {
    const name = new URL(url).pathname.split("/").pop() || "";
    return name.match(/-v0-([^./?]+)/)?.[1] || name.replace(/\.[^.]+$/, "");
  } catch {
    return "";
  }
}

function validWindow(cutoff, through) {
  const lower = Date.parse(cutoff), upper = Date.parse(through);
  if (!Number.isFinite(lower) || !Number.isFinite(upper) || lower >= upper) {
    throw new Error("Explicit valid cutoff and capture-through timestamps are required");
  }
  return { lower, upper };
}

export async function readCards(tab) {
  return tab.playwright.evaluate(() => {
    const mediaHosts = new Set(["i.redd.it", "preview.redd.it", "external-preview.redd.it"]);
    const sourceAssetId = value => {
      try {
        const name = new URL(value, location.href).pathname.split("/").pop() || "";
        return name.match(/-v0-([^./?]+)/)?.[1] || name.replace(/\.[^.]+$/, "");
      } catch { return ""; }
    };
    const cards = [...document.querySelectorAll("shreddit-post")];
    return cards.map(post => {
      const id = String(post.getAttribute("id") || "").replace(/^t3_/, "");
      const permalink = post.getAttribute("permalink") || post.getAttribute("content-href") || "";
      let url = "";
      try { url = new URL(permalink, location.origin).href; } catch {}
      const title = post.getAttribute("post-title") || post.querySelector('[slot="title"]')?.innerText?.trim() || "";
      const datetime = post.getAttribute("created-timestamp") || "";
      const author = post.getAttribute("author") || "";
      const bodyNode = post.querySelector('[slot="text-body"]');
      const text = String(bodyNode?.innerText || "").trim();
      const media = post.querySelector('[slot="post-media-container"]');
      const images = media ? [...media.querySelectorAll("img")].flatMap(img => {
        const values = [img.getAttribute("src"), img.currentSrc];
        for (const candidate of String(img.getAttribute("srcset") || "").split(",")) {
          const value = candidate.trim().split(/\s+/)[0];
          if (value) values.push(value);
        }
        return [...new Set(values.filter(Boolean))].filter(value => {
          try { return mediaHosts.has(new URL(value, location.href).hostname); } catch { return false; }
        }).map(src => ({ src, asset_id: sourceAssetId(src), alt: img.getAttribute("alt") || "" }));
      }) : [];
      let outbound = post.getAttribute("content-href") || "";
      try { outbound = new URL(outbound, location.href).href; } catch {}
      const links = [...post.querySelectorAll("a[href]")].map(a => ({
        url: new URL(a.getAttribute("href"), location.href).href,
        text: String(a.innerText || a.getAttribute("aria-label") || "").trim(),
      })).filter(link => link.url && link.text);
      const rawAttributes = Object.fromEntries([...post.attributes].map(attribute => [attribute.name, attribute.value]));
      return {
        id, url, datetime, author, title, text,
        type: post.getAttribute("post-type") || "",
        outbound: outbound === url ? "" : outbound,
        images, links, rawAttributes,
        feed: { id, url, datetime, author, title, text, images: images.map(image => ({ ...image })) },
        verification: { status: "unresolved", reason: "Feed-card preview; detail page not yet verified" },
      };
    }).filter(card => card.id && card.url && card.datetime);
  });
}

/** Expand and capture the classic Reddit listing page when the new feed stops paging. */
export async function expandClassicSelfText(tab, { maxClicks = 100 } = {}) {
  const selector = ".thing.link .expando-button.collapsed.selftext";
  await tab.playwright.waitForTimeout(400);
  const initialCount = await tab.playwright.locator(selector).count();
  let clicks = 0, stalled = 0;
  while (clicks < maxClicks) {
    const before = await tab.playwright.locator(selector).count();
    if (!before) break;
    try {
      await tab.playwright.locator(selector).first().click({ timeoutMs: 10000 });
    } catch {
      await tab.playwright.waitForTimeout(400);
      const afterError = await tab.playwright.locator(selector).count();
      if (afterError < before) {
        clicks++;
        stalled = 0;
        continue;
      }
      stalled++;
      if (stalled >= 2) break;
      continue;
    }
    let after = before;
    for (let wait = 0; wait < 8 && after >= before; wait++) {
      await tab.playwright.waitForTimeout(150);
      after = await tab.playwright.locator(selector).count();
    }
    clicks++;
    if (after >= before) {
      stalled++;
      if (stalled >= 2) break;
    } else {
      stalled = 0;
    }
  }
  return { initialCount, clicks, remaining: await tab.playwright.locator(selector).count() };
}

/** Read cards from old.reddit.com after expanding their self-text previews. */
export async function readClassicCards(tab) {
  return tab.playwright.evaluate(() => {
    const mediaHosts = new Set(["i.redd.it", "preview.redd.it", "external-preview.redd.it"]);
    const sourceAssetId = value => {
      try {
        const name = new URL(value, location.href).pathname.split("/").pop() || "";
        return name.match(/-v0-([^./?]+)/)?.[1] || name.replace(/\.[^.]+$/, "");
      } catch { return ""; }
    };
    const posts = [...document.querySelectorAll(".thing.link:not(.promotedlink)")];
    return posts.map(post => {
      const fullname = post.getAttribute("data-fullname") || "";
      const id = fullname.replace(/^t3_/, "") || post.id.replace(/^thing_t3_/, "");
      const permalink = post.getAttribute("data-permalink") || post.querySelector("a.title[href]")?.getAttribute("href") || "";
      let url = "";
      try { url = new URL(permalink, "https://www.reddit.com").href; } catch {}
      const titleNode = post.querySelector("a.title");
      const title = String(titleNode?.innerText || "").trim();
      const timestamp = Number(post.getAttribute("data-timestamp"));
      const datetime = Number.isFinite(timestamp) ? new Date(timestamp).toISOString() : "";
      const author = post.getAttribute("data-author") || post.querySelector(".author")?.innerText?.trim() || "";
      const bodyNode = post.querySelector(".usertext-body .md");
      const text = String(bodyNode?.innerText || "").trim();
      const collapsed = Boolean(post.querySelector(".expando-button.collapsed.selftext"));
      const mediaComplete = post.getAttribute("data-is-gallery") !== "true" && !/gallery/i.test(post.getAttribute("data-type") || "");
      const dataUrl = post.getAttribute("data-url") || "";
      let outbound = "";
      try {
        const candidate = new URL(dataUrl, "https://www.reddit.com").href;
        outbound = new URL(candidate).pathname.startsWith("/r/") && new URL(candidate).hostname.endsWith("reddit.com") ? "" : candidate;
      } catch {}
      const images = [...post.querySelectorAll(".expando img, .thumbnail img")].flatMap(img => {
        const src = img.currentSrc || img.getAttribute("src") || "";
        if (!src) return [];
        try {
          if (!mediaHosts.has(new URL(src, location.href).hostname)) return [];
        } catch { return []; }
        return [{ src, source_asset_id: sourceAssetId(src), alt: img.getAttribute("alt") || "" }];
      });
      const links = [...(bodyNode?.querySelectorAll("a[href]") || [])].map(anchor => ({
        url: new URL(anchor.getAttribute("href"), location.href).href,
        text: String(anchor.innerText || anchor.getAttribute("aria-label") || "").trim(),
      })).filter(link => link.url && link.text);
      const rawAttributes = Object.fromEntries([...post.attributes].map(attribute => [attribute.name, attribute.value]));
      const verification = {
        status: text && !collapsed && mediaComplete && id && title && datetime ? "verified" : "unresolved",
        basis: "built_in_browser_classic_feed",
        id_matches: Boolean(id && fullname === `t3_${id}`),
        title_matches: Boolean(title && title === String(titleNode?.innerText || "").trim()),
        timestamp_matches: Boolean(datetime && Date.parse(datetime) === timestamp),
        expanded: !collapsed,
        media_complete: mediaComplete,
        reason: text && !collapsed && mediaComplete
          ? "Full self-text was captured from the expanded classic Reddit feed card."
          : "Post text or attachment completeness remains unresolved in the classic feed; open the detail page.",
      };
      return {
        id, url, datetime, timestamp_precision: "seconds", author, title, text,
        type: post.getAttribute("data-type") || "",
        outbound, images, links, rawAttributes, verified: verification.status === "verified", verification,
        feed: { id, url, datetime, author, title, text, images: images.map(image => ({ ...image })) },
      };
    }).filter(card => card.id && card.url && card.datetime);
  });
}

/** One bounded list step. Call again after a user-visible scroll to checkpoint inventory. */
export async function captureList({
  tab, url, cutoff, through, records = [], oldestObserved = null,
  cutoffCrossed = false, scroll, maxSteps = 1, checkpoint = async () => {},
}) {
  const { lower, upper } = validWindow(cutoff, through);
  if (maxSteps > 1 && typeof scroll !== "function") throw new Error("Provide a browser-runtime scroll callback");
  if (await tab.url() !== url) await tab.goto(url);
  const seen = new Map(records.map(record => [record.id, record]));
  let oldest = oldestObserved ? Date.parse(oldestObserved) : Infinity;
  let crossed = cutoffCrossed;
  for (let step = 0; step < maxSteps; step++) {
    const cards = await readCards(tab);
    for (const card of cards) {
      const instant = Date.parse(card.datetime);
      if (!Number.isFinite(instant)) continue;
      const sticky = Object.hasOwn(card.rawAttributes || {}, "stickied");
      // Reddit can keep highlighted posts at the top of /new. They are valid
      // interval records but cannot establish that chronological pagination
      // has reached the exclusive cutoff.
      if (!sticky && instant < oldest) oldest = instant;
      if (!sticky && instant <= lower) crossed = true;
      if (instant <= lower || instant > upper) continue;
      const previous = seen.get(card.id);
      if (!previous || card.text.length > previous.text.length) seen.set(card.id, card);
    }
    await checkpoint([...seen.values()], {
      oldestObserved: Number.isFinite(oldest) ? new Date(oldest).toISOString() : null,
      cutoffCrossed: crossed,
      step: step + 1,
    });
    if (crossed || step + 1 === maxSteps) break;
    await scroll(tab);
  }
  const oldestValue = Number.isFinite(oldest) ? new Date(oldest).toISOString() : null;
  return {
    records: [...seen.values()], oldestObserved: oldestValue, cutoffCrossed: crossed,
    coverage: crossed ? "boundary_reached" : "in_progress",
    coverage_note: crossed
      ? `The Reddit new-feed inventory reached ${oldestValue}, at or before the exclusive cutoff.`
      : "The Reddit new-feed inventory has not yet reached the exclusive cutoff.",
  };
}
