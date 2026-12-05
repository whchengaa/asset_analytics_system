/** Capture Reddit post details from an initialized built-in-browser tab. */
import { readCards } from "./reddit_list.mjs";

const normalize = value => String(value || "").replace(/\s+/g, " ").trim();
const postId = value => String(value || "").replace(/^t3_/, "");

function textMatchesOpening(opening, body) {
  const prefix = normalize(opening).replace(/(?:…|\.\.\.)$/, "");
  if (!prefix) return null;
  return normalize(body).startsWith(prefix);
}

async function readPost(tab, record) {
  const id = postId(record.id);
  const postSelector = `shreddit-post[id="t3_${id}"]`;
  const post = tab.playwright.locator(postSelector);
  if (await post.count() !== 1) return null;
  // Reddit may render a referenced post and the current post with duplicate
  // rtjson IDs in the same detail view. Scope the source body to its canonical
  // text-body wrapper so strict locators read the current post, not the quote.
  const bodySelector = `shreddit-post-text-body #t3_${id}-post-rtjson-content`;
  const bodyNode = tab.playwright.locator(bodySelector);
  const fallbackBody = tab.playwright.locator(`${postSelector} [slot="text-body"]`);
  const body = (await bodyNode.count())
    ? await bodyNode.innerText({ timeoutMs: 15000 })
    : (await fallbackBody.count()) ? await fallbackBody.innerText({ timeoutMs: 15000 }) : "";
  const titleNode = tab.playwright.locator(`#post-title-t3_${id}`);
  const title = (await titleNode.count()) ? await titleNode.innerText({ timeoutMs: 15000 }) : await post.getAttribute("post-title") || "";
  const datetime = await post.getAttribute("created-timestamp", { timeoutMs: 15000 }) || "";
  const author = await post.getAttribute("author", { timeoutMs: 15000 }) || "";
  let bodyButtons = [], bodyInspectionStatus = "verified";
  try {
    bodyButtons = await tab.playwright.locator(`${bodySelector} button, ${bodySelector} [role="button"]`).allTextContents({ timeoutMs: 15000 });
  } catch (error) {
    bodyInspectionStatus = `unresolved: ${String(error)}`;
  }
  const showMore = bodyButtons.map(value => normalize(value)).find(value =>
    /^(show more|see more|read more|显示更多|查看更多|展开更多)$/i.test(value)
  ) || "";
  let clamped = false;
  try {
    clamped = await tab.playwright.locator(`${bodySelector} .line-clamp-3, ${bodySelector} .line-clamp-6`).count() > 0;
  } catch (error) {
    bodyInspectionStatus = `unresolved: ${String(error)}`;
  }
  const mediaSelector = `${postSelector} [slot="post-media-container"]`;
  let images = [], galleryLabel = null, nextButtons = [], mediaCaptureStatus = "verified";
  try {
    const mediaTextNode = tab.playwright.locator(mediaSelector);
    const mediaText = (await mediaTextNode.count()) ? await mediaTextNode.innerText({ timeoutMs: 15000 }) : "";
    galleryLabel = mediaText.match(/(?:Item|项)\s*(\d+)\s*\/\s*(\d+)/i);
    const imageLocator = tab.playwright.locator(`${mediaSelector} img`);
    images = (await imageLocator.count()) ? await imageLocator.evaluateAll(imgs => imgs.flatMap(img => {
      const values = [img.getAttribute("src"), img.currentSrc];
      for (const candidate of String(img.getAttribute("srcset") || "").split(",")) {
        const value = candidate.trim().split(/\s+/)[0];
        if (value) values.push(value);
      }
      return [...new Set(values.filter(Boolean))].filter(value => {
        try { return ["i.redd.it", "preview.redd.it", "external-preview.redd.it"].includes(new URL(value, location.href).hostname); }
        catch { return false; }
      }).map(src => {
        const name = new URL(src, location.href).pathname.split("/").pop() || "";
        const assetId = name.match(/-v0-([^./?]+)/)?.[1] || name.replace(/\.[^.]+$/, "");
        return { sequence: 0, source_asset_id: assetId, src, alt: img.getAttribute("alt") || "" };
      });
    })) : [];
    nextButtons = (await tab.playwright.locator(`${mediaSelector} button`).count())
      ? await tab.playwright.locator(`${mediaSelector} button`).evaluateAll(buttons => buttons.map(button => ({
        label: `${button.getAttribute("aria-label") || ""} ${button.innerText || ""}`.trim(),
        enabled: !button.disabled && button.getAttribute("aria-disabled") !== "true",
      }))) : [];
  } catch (error) {
    mediaCaptureStatus = `unresolved: ${String(error)}`;
  }
  const hasNext = nextButtons.some(button => /next page|下一页/i.test(button.label) && button.enabled);
  let links = [], outbound = "", linkPreview = "", quoteText = "", quoteLink = "";
  const supplementalErrors = [];
  try {
    const linkLocator = tab.playwright.locator(`${bodySelector} a[href]`);
    links = (await linkLocator.count()) ? await linkLocator.evaluateAll(anchors => anchors.map(anchor => ({
      url: new URL(anchor.getAttribute("href"), location.href).href,
      text: String(anchor.innerText || anchor.getAttribute("aria-label") || "").trim(),
    })).filter(link => link.url && link.text)) : [];
  } catch (error) { supplementalErrors.push(`links: ${String(error)}`); }
  try { outbound = await post.getAttribute("content-href", { timeoutMs: 15000 }) || ""; }
  catch (error) { supplementalErrors.push(`outbound: ${String(error)}`); }
  try {
    const previewNode = tab.playwright.locator(`${mediaSelector} [data-testid], ${mediaSelector} faceplate-tracker`);
    linkPreview = (await previewNode.count()) ? await previewNode.first().innerText({ timeoutMs: 15000 }) : "";
  } catch (error) { supplementalErrors.push(`link preview: ${String(error)}`); }
  const quoteSelector = `${postSelector} shreddit-crosspost, ${postSelector} [slot*=crosspost], ${postSelector} shreddit-post[crosspost-parent-id]`;
  try {
    const quoteNode = tab.playwright.locator(quoteSelector);
    quoteText = (await quoteNode.count()) ? await quoteNode.first().innerText({ timeoutMs: 15000 }) : "";
  } catch (error) { supplementalErrors.push(`quoted post text: ${String(error)}`); }
  try { quoteLink = await post.getAttribute("crosspost-parent-permalink", { timeoutMs: 15000 }) || ""; }
  catch (error) { supplementalErrors.push(`quoted post link: ${String(error)}`); }
  try {
    const quoteLinkNode = tab.playwright.locator(`${quoteSelector} a[href*="/comments/"]`);
    if ((await quoteLinkNode.count()) && !quoteLink) quoteLink = await quoteLinkNode.first().getAttribute("href", { timeoutMs: 15000 }) || "";
  } catch (error) { supplementalErrors.push(`quoted post link: ${String(error)}`); }
  let quoteUrl = "";
  try { quoteUrl = quoteLink ? new URL(quoteLink, await tab.url()).href : ""; } catch {}
  const attributeNames = ["id", "post-title", "created-timestamp", "author", "post-type", "content-href", "crosspost-parent-id", "crosspost-parent-permalink"];
  const rawAttributes = { ...(record.rawAttributes || {}) };
  for (const name of attributeNames) {
    try {
      const value = await post.getAttribute(name, { timeoutMs: 15000 });
      if (value !== null) rawAttributes[name] = value;
    } catch (error) { supplementalErrors.push(`attribute ${name}: ${String(error)}`); }
  }
  return {
    id,
    resolvedUrl: await tab.url(),
    title: normalize(title),
    datetime,
    author,
    text: String(body || "").trim(),
    truncated: Boolean(showMore || clamped || bodyInspectionStatus !== "verified"),
    showMore,
    images,
    mediaCaptureStatus,
    bodyInspectionStatus,
    supplementalCaptureStatus: supplementalErrors.length ? `unresolved: ${supplementalErrors.join("; ")}` : "verified",
    links,
    outbound,
    linkPreview,
    gallery: galleryLabel ? { current: Number(galleryLabel[1]), total: Number(galleryLabel[2]), hasNext } : null,
    quote: quoteUrl || quoteText ? { url: quoteUrl, text: normalize(quoteText) } : null,
    rawAttributes,
  };
}

function verify(record, detail, { quoteTarget, mediaComplete }) {
  const expectedId = postId(record.id);
  const resolvedId = detail ? new URL(detail.resolvedUrl).pathname.match(/\/comments\/([^/]+)(?:\/|$)/)?.[1] : null;
  const idMatches = detail?.id === expectedId && resolvedId === expectedId;
  const titleMatches = Boolean(normalize(detail?.title) && (quoteTarget || normalize(detail.title) === normalize(record.title)));
  const opening = record.text || record.mainText || record.feed?.text || "";
  const openingMatches = textMatchesOpening(opening, detail?.text || "");
  const expanded = detail?.truncated === false;
  const observedTimestamp = Date.parse(detail?.datetime || "");
  const listedTimestamp = Date.parse(record.datetime || "");
  const timestampTolerance = record.timestamp_precision === "seconds" ? 999 : 0;
  const timestampMatches = Number.isFinite(observedTimestamp) && (quoteTarget || (Number.isFinite(listedTimestamp)
    && Math.abs(observedTimestamp - listedTimestamp) <= timestampTolerance));
  const verified = idMatches && titleMatches && (openingMatches === null || openingMatches)
    && expanded && timestampMatches && mediaComplete;
  return {
    status: verified ? "verified" : "unresolved",
    basis: "built_in_browser_detail",
    id_matches: idMatches,
    title_matches: titleMatches,
    opening_matches: openingMatches,
    expanded,
    timestamp_matches: timestampMatches,
    media_complete: mediaComplete,
    reason: verified ? "" : !idMatches ? "The requested post ID is not present on the detail page"
      : !titleMatches ? "The detail title does not exactly match the feed card"
      : openingMatches === false ? "The detail post text does not start with the feed-card opening"
      : !expanded ? "Post text remains collapsed or truncated"
      : !timestampMatches ? "The detail timestamp is missing or differs from the feed card"
      : "The post media or the full gallery sequence could not be verified",
  };
}

export async function capturePost(tab, record, { attempts = 3, maxGallerySlides = 40, followQuote = true, quoteTarget = false } = {}) {
  const expectedId = postId(record.id);
  if (!expectedId || !record.url) throw new Error("A Reddit post ID and detail URL are required");
  let detail = null, evidence = null, galleryImages = [], galleryState = null;
  for (let attempt = 0; attempt < attempts; attempt++) {
    try {
      let navigationError = null;
      if (await tab.url() !== record.url) {
        try { await tab.goto(record.url); }
        catch (error) { navigationError = error; }
      } else if (attempt) {
        try { await tab.reload(); }
        catch (error) { navigationError = error; }
      }
      // Reddit can return from navigation before its post component is rendered.
      // Wait for the exact requested ID before reading title/body so we never
      // capture stale content from the prior detail page. A browser-level
      // navigation timeout can fire even after Reddit has rendered the target,
      // so the exact-ID wait is authoritative; if it also fails, retain both
      // errors for diagnosis.
      const exactPost = tab.playwright.locator(`shreddit-post[id="t3_${expectedId}"]`);
      try {
        if (await exactPost.count() !== 1) {
          await exactPost.waitFor({ state: "attached", timeoutMs: 15000 });
        }
      } catch (waitError) {
        if (navigationError) throw new Error(`${navigationError}; ${waitError}`);
        throw waitError;
      }
      detail = await readPost(tab, record);
      for (let expansion = 0; detail?.truncated && detail.showMore && expansion < 4; expansion++) {
        const post = tab.playwright.locator(`shreddit-post[id="t3_${expectedId}"]`);
        const more = post.getByText(detail.showMore, { exact: true });
        if (await more.count() !== 1) break;
        await more.click();
        detail = await readPost(tab, record);
      }
      galleryImages = [];
      galleryState = null;
      const visited = new Set();
      let mediaComplete = detail?.mediaCaptureStatus === "verified";
      const galleryTotal = detail?.gallery?.total;
      for (let slide = 0; detail && slide < maxGallerySlides; slide++) {
        const slideNumber = detail.gallery?.current || (slide + 1);
        mediaComplete &&= detail.mediaCaptureStatus === "verified";
        if (galleryTotal !== undefined) {
          mediaComplete &&= detail.gallery?.total === galleryTotal && slideNumber === slide + 1
            && detail.images.length > 0;
          visited.add(slideNumber);
        }
        for (const image of detail.images) {
          const key = image.source_asset_id || image.src;
          const existing = galleryImages.find(item => (item.source_asset_id || item.src) === key);
          if (existing) {
            if (new URL(image.src).hostname === "i.redd.it" && new URL(existing.src).hostname !== "i.redd.it") {
              Object.assign(existing, { src: image.src, alt: image.alt || existing.alt, source_asset_id: image.source_asset_id, sequence: slideNumber });
            }
          } else {
            galleryImages.push({ ...image, sequence: slideNumber });
          }
        }
        galleryState = detail.gallery;
        if (!detail.gallery?.hasNext) break;
        const next = tab.playwright.locator(`shreddit-post[id="t3_${expectedId}"] [slot="post-media-container"] button[aria-label="下一页"], shreddit-post[id="t3_${expectedId}"] [slot="post-media-container"] button[aria-label*="Next page" i]`);
        if (await next.count() !== 1) break;
        await next.click();
        detail = await readPost(tab, record);
      }
      if (detail) detail = { ...detail, images: galleryImages, gallery: galleryState };
      const hasGallery = galleryTotal !== undefined || /gallery|multi_media/i.test(detail?.rawAttributes?.["post-type"] || "");
      mediaComplete &&= hasGallery
        ? Boolean(galleryState && !galleryState.hasNext && visited.size === galleryTotal && galleryImages.length >= galleryTotal)
        : !galleryState?.hasNext;
      evidence = verify(record, detail, { quoteTarget, mediaComplete });
      if (evidence.status === "verified") break;
    } catch (error) {
      evidence = { status: "unresolved", basis: "built_in_browser_detail", reason: String(error) };
    }
  }
  const result = {
    ...record,
    ...(evidence?.status === "verified" && record.timestamp_precision === "seconds" && detail?.datetime
      ? { datetime: detail.datetime }
      : {}),
    detail: detail ? { ...detail, verified: evidence?.status === "verified", openingMatched: evidence?.opening_matches, verification: evidence } : null,
    verified: evidence?.status === "verified",
    capture_status: evidence?.reason || "Detail page verified by post ID, title, timestamp and body opening.",
    quote: detail?.quote ? { ...detail.quote, verification: { status: "unresolved", reason: "Quoted post requires its own detail capture." } }
      : { url: "", text: "", verification: { status: "verified_none" } },
  };
  if (detail?.quote?.url && followQuote) {
    const match = detail.quote.url.match(/\/comments\/([^/]+)/);
    const quoteRecord = { id: match?.[1] || "", url: detail.quote.url };
    if (quoteRecord.id) {
      const quotedCapture = await capturePost(tab, quoteRecord, { attempts, maxGallerySlides, followQuote: false, quoteTarget: true });
      result.quotedCapture = quotedCapture;
      result.quote.verification = { status: quotedCapture.verified ? "verified" : "unresolved", reason: quotedCapture.capture_status };
      if (quotedCapture.verified) {
        result.quote.text = quotedCapture.detail.text;
        result.quote.published_at = quotedCapture.detail.datetime;
      }
    }
  }
  return result;
}

export async function captureDetails({ tab, records, limit = 5, checkpoint = async () => {} }) {
  if (!Number.isInteger(limit) || limit < 1 || limit > 5) throw new Error("Capture 1–5 Reddit records per call");
  const results = [];
  for (const record of records.slice(0, limit)) {
    const result = await capturePost(tab, record);
    results.push(result);
    await checkpoint(result); // Persist each successful or unresolved detail result before continuing.
  }
  return results;
}

export { readCards };
