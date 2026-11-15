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
