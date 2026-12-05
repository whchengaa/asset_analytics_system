import assert from "node:assert/strict";
import { test } from "node:test";
import { verification, capturePost, captureDetails } from "../../src/source_ingestion/browser/twitter_detail.mjs";

const card = {url:"https://x.com/a/status/123", mainText:"Opening text"};
const good = {id:"123",resolvedUrl:card.url,mainText:"Opening text\n2026\n100",datetime:"2026-01-01T00:00:00Z",truncated:false,imageUrls:[],quoteUrl:null,quoteText:""};

test("wrong page ID is never accepted", () => {
  assert.equal(verification(card, {...good, resolvedUrl:"https://x.com/a/status/456"}).status,"unresolved");
  assert.equal(verification(card, {...good, id:"456"}).status,"unresolved");
});
test("opening text, timestamp and expansion all required", () => {
  assert.equal(verification(card, good).status,"verified");
  for (const variant of [{mainText:"Wrong"},{datetime:null},{truncated:true}]) assert.equal(verification(card,{...good,...variant}).status,"unresolved");
  assert.equal(verification({...card,mainText:""},good).status,"unresolved");
});
test("failed identity does not replace captured text", async () => {
  const tab={url:async()=>card.url,playwright:{domSnapshot:async()=>"",evaluate:async()=>({...good,id:"456"})}};
  const result=await capturePost(tab,card,{attempts:1});
  assert.equal(result.verification.status,"unresolved");
  assert.equal(result.fullText,undefined);
});
test("verified detail keeps numeric lines and records a checkpoint", async () => {
  const tab={url:async()=>card.url,playwright:{domSnapshot:async()=>"",evaluate:async()=>good}};
  let count=0;
  const results=await captureDetails({tab,records:[card],checkpoint:async rows=>{count=rows.length;}});
  assert.equal(results[0].fullText,"Opening text\n2026\n100");
  assert.equal(count,1);
});
test("empty quote opening remains unresolved", () => {
  assert.equal(verification({url:card.url,mainText:""},good).status,"unresolved");
});

test("blank cards need independently rendered text or explicitly loaded own media", () => {
  const blank = {...card,mainText:""};
  assert.equal(verification(blank,{...good,bodyEvidence:"rendered_text"}).status,"verified");
  assert.equal(verification(blank,{...good,mainText:"",bodyEvidence:"loaded_media_only"}).status,"verified");
  assert.equal(verification(blank,{...good,mainText:"",bodyEvidence:"rendered_text"}).status,"unresolved");
  assert.equal(verification(blank,{...good,datetime:null,bodyEvidence:"rendered_text"}).status,"unresolved");
});

test("an exact URL with stale text cannot replace the saved card", async () => {
  const tab={url:async()=>card.url,playwright:{domSnapshot:async()=>"",waitForTimeout:async()=>{},
    evaluate:async()=>({...good,mainText:"different opening"})}};
  const result=await capturePost(tab,card,{attempts:1});
  assert.equal(result.verification.status,"unresolved");
  assert.equal(result.fullText,undefined);
});

test("a blank quote card is checked on its own detail page", async () => {
  const quoteUrl="https://x.com/b/status/456";
  let url=card.url;
  const tab={url:async()=>url,goto:async(value)=>{url=value;},playwright:{domSnapshot:async()=>"",
    evaluate:async()=>url===card.url ? {...good,quoteUrl} :
      {...good,id:"456",resolvedUrl:url,mainText:"",bodyEvidence:"loaded_media_only"}}};
  const result=await capturePost(tab,card,{attempts:1});
  assert.equal(result.quoteVerification.status,"verified");
  assert.equal(result.quotedCapture.verification.matched_id,"456");
});

const redditUrl = id => `https://www.reddit.com/r/test/comments/${id}/post/`;
const redditDate = "2026-01-01T00:00:00Z";

function redditTab({gallery = false, crosspost = false} = {}) {
  let url = redditUrl("abc");
  const id = () => new URL(url).pathname.split("/")[4];
  const title = () => "Title " + id();
  const body = () => "Body " + id();
  return {
    url: async () => url,
    goto: async value => { url = value; },
    playwright: {
      locator(selector) {
        const main = selector === `shreddit-post[id="t3_${id()}"]`;
        const media = selector.endsWith('[slot="post-media-container"]');
        const image = selector.endsWith(" img");
        const buttons = selector.endsWith(" button");
        const textBody = selector.endsWith("-post-rtjson-content");
        const titleNode = selector.startsWith("#post-title");
        return {
          count: async () => +(main || textBody || titleNode || (gallery && (media || image || buttons))),
          innerText: async () => titleNode ? title() : media ? "Item 1 / 3" : body(),
          getAttribute: async key => ({
            "post-title": title(), "created-timestamp": redditDate,
            "crosspost-parent-permalink": crosspost && id() === "abc" ? redditUrl("xyz") : "",
          })[key] || null,
          allTextContents: async () => [],
          evaluateAll: async () => image
            ? [{src: "https://i.redd.it/asset.jpg", source_asset_id: "asset", alt: ""}]
            : [{label: "Next page", enabled: true}],
        };
      },
    },
  };
}

test("Reddit refuses to verify a partially visited gallery", async () => {
  const { capturePost } = await import("../../src/source_ingestion/browser/reddit_detail.mjs");
  const result = await capturePost(redditTab({gallery: true}),
    {id: "abc", url: redditUrl("abc"), title: "Title abc", datetime: redditDate, text: "Body abc"}, {attempts: 1});
  assert.equal(result.detail.images.length, 1);
  assert.equal(result.detail.verification.media_complete, false);
  assert.equal(result.verified, false);
});

test("Reddit verifies the crosspost independently on its own detail page", async () => {
  const { capturePost } = await import("../../src/source_ingestion/browser/reddit_detail.mjs");
  const result = await capturePost(redditTab({crosspost: true}),
    {id: "abc", url: redditUrl("abc"), title: "Title abc", datetime: redditDate, text: "Body abc"}, {attempts: 1});
  assert.equal(result.verified, true, result.capture_status);
  assert.equal(result.quote.verification.status, "verified");
  assert.equal(result.quote.text, "Body xyz");
});
