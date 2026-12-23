"""Offline page checks, using the same Node/DOM-stub approach as test_modes."""
import json
from pathlib import Path
import re
import subprocess
import unittest


PAGE = Path("worker/src/page.html").read_text()
SCRIPT = PAGE.split("<script>", 1)[1].split("</script>", 1)[0].replace("load().then(tick);", "")
DOM = r'''
import assert from "node:assert/strict";
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.attributes = {}; this.events = {}; this.style = {}; this.value = ""; }
  appendChild(child) { this.children.push(child); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return this.attributes[key]; }
  addEventListener(key, fn) { this.events[key] = fn; }
  get textContent() { return this.children.map(child => child.textContent).join(""); }
  set textContent(text) { this.children = [{textContent: String(text)}]; }
  querySelectorAll(selector) {
    const match = el => selector === "[data-i18n]" ? el.attributes["data-i18n"] :
      selector === "details" ? el.tag === "details" :
      el.tag === "input" && ["text", "password"].includes(el.attributes.type);
    return this.children.flatMap(child => child instanceof Element ? [...(match(child) ? [child] : []), ...child.querySelectorAll(selector)] : []);
  }
}
const nodes = Object.fromEntries(["app", "bar", "barmsg", "savebtn", "lang-en", "lang-zh"].map(id => [id, new Element("div")]));
const staticNodes = [new Element("title"), new Element("p"), nodes.savebtn];
["page_title", "loading", "save_preview"].forEach((key, i) => staticNodes[i].setAttribute("data-i18n", key));
nodes.app.appendChild(staticNodes[1]);
globalThis.document = {
  documentElement: {},
  createElement: tag => new Element(tag),
  createTextNode: text => ({textContent: text}),
  getElementById: id => nodes[id],
  querySelectorAll: selector => selector === "[data-i18n]" ? staticNodes : [languageHeader]
};
const languageHeader = new Element("header");
languageHeader.setAttribute("data-i18n-aria-label", "language_label");
const stored = {};
const writes = [];
globalThis.localStorage = {getItem: key => stored[key] || null, setItem: (key, value) => { stored[key] = value; writes.push([key, value]); }};
Object.defineProperty(globalThis, "navigator", {value: {language: "zh-CN", languages: ["zh-CN"]}, configurable: true});
const requests = [];
globalThis.fetch = async (path, options) => { requests.push([path, options]); return {ok: true, json: async () => ({})}; };
globalThis.alert = message => { throw new Error("Unexpected alert: " + message); };
globalThis.confirm = () => true;
function descendants(el) { return [el, ...el.children.flatMap(child => child instanceof Element ? descendants(child) : [])]; }
function button(el, label) { return descendants(el).find(el => el.tag === "button" && el.textContent === label); }
function fixture() {
  S = {version:"test", now: 1000, agent_seen: 990, interval: 10, intervals: [5,10,15,30], history: [], subs: [], cleanups: [],
    inventory: {b_target: "b@example.com", outlook: [{name:"Fresh"}], icloud: ["Cloud"], sa_email: "sa@example.com", a_account: "a@example.com",
      last_run: {ok:true, at:900, errors:[]}, leftovers: [{kind:"sync", name:"B-Fresh", target:"b@example.com", count:3}]}};
  M = fromBody(emptyBody());
}
'''


class PageI18nTest(unittest.TestCase):
    def node(self, assertions, before=""):
        result = subprocess.run(["node", "--input-type=module", "-e", DOM + before + SCRIPT + assertions], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_status_errors_are_visible_banners_in_both_languages(self):
        self.node(r'''
fixture();
const error = "A-Krow: ~g 'Meet Xu' @ 2026-10-21: HttpError: HTTP 403 calendar/forbiddenForNonCreator: The operation can only be performed by the creator of the event. (https://example)";
for (const lang of ["en", "zh"]) {
  setLanguage(lang);
  S.inventory.current_error = error;
  S.inventory.last_run = {ok:false, at:900, errors:[error]};
  assert.equal(serverText(error), error);
  const blocks = statusBlock();
  const banners = blocks.filter(el => el.className === "banner err");
  assert.equal(banners.length, 2);
  for (const key of ["current_error", "last_errors"]) {
    const banner = banners.find(el => el.textContent.includes(t(key)));
    assert.ok(banner);
    assert.ok(banner.textContent.includes(error));
    assert.equal(banner.attributes.role, "status");
    assert.equal(descendants(banner).filter(el => el.tag === "details").length, 0);
  }
  assert.equal(blocks.filter(el => el.tag === "details").length, 0);
}
''')

    def test_first_visit_english_even_with_chinese_browser(self):
        self.assertIn('<html lang="en">', PAGE)
        self.assertIn('id="lang-en"', PAGE)
        self.assertIn('id="lang-zh"', PAGE)
        self.node('''
assert.equal(language, "en");
assert.equal(document.documentElement.lang, "en");
assert.equal(staticNodes[0].textContent, "calsync settings");
assert.equal(staticNodes[1].textContent, "Loading…");
assert.equal(nodes.savebtn.textContent, "Save and preview");
assert.equal(writes.length, 0);
fixture(); render();
for (const text of ["Calendar sync", "iCloud calendars", "Subscription calendars", "Revision history", "Sync frequency", "Off", "Two-way", "Merge into B", "Unconfigured"]) assert.ok(nodes.app.textContent.includes(text), text);
assert.equal(nodes["lang-en"].getAttribute("aria-pressed"), "true");
assert.equal(languageHeader.getAttribute("aria-label"), "Language");
''')

    def test_saved_preference_invalid_value_and_unavailable_storage(self):
        for preference, expected in [("zh", "zh"), ("en", "en"), ("fr", "en")]:
            with self.subTest(preference=preference):
                self.node(f'assert.equal(language, {json.dumps(expected)});', f'stored["calsync.language"] = {json.dumps(preference)};\n')
        self.node('''
assert.equal(language,"en"); setLanguage("zh");
assert.equal(document.documentElement.lang, "zh-CN");
''', 'localStorage.getItem = localStorage.setItem = () => { throw Error("storage blocked"); };\n')

    def test_toggle_rerenders_and_preserves_inputs_details_and_config(self):
        self.node('''
fixture();
M.calendars.push({name:"Fresh", google_id:"id@group.calendar.google.com", a_mode:"two-way", b_merge:true});
M.mirrors.push({name:"Cloud",icloud:"Cloud",outlook:true,a:"",_wantA:true,b:false});
render();
const before = JSON.stringify(strip(M));
const inputs = nodes.app.querySelectorAll('input[type="text"], input[type="password"]');
inputs.forEach((input,i) => {input.value = "typed-"+i;});
inputs.find(el => el.attributes.type === "password").value = "https://private.example/secret";
const values = inputs.map(el => el.value);
nodes.app.querySelectorAll("details")[0].open = true;
nodes["lang-zh"].events.click();
assert.equal(language,"zh");
assert.deepEqual(writes, [["calsync.language","zh"]]);
assert.equal(document.documentElement.lang,"zh-CN");
assert.equal(languageHeader.getAttribute("aria-label"),"语言");
for (const text of ["日历同步", "iCloud 日历", "订阅日历", "历史版本", "同步频率", "双向", "合并进B", "复制"]) assert.ok(nodes.app.textContent.includes(text), text);
assert.deepEqual(nodes.app.querySelectorAll('input[type="text"], input[type="password"]').map(el => el.value), values);
assert.equal(nodes.app.querySelectorAll("details")[0].open,true);
assert.equal(JSON.stringify(strip(M)),before);
assert.equal(requests.length,0);
nodes["lang-en"].events.click();
assert.ok(nodes.app.textContent.includes("Calendar sync"));
assert.equal(nodes["lang-zh"].getAttribute("aria-pressed"),"false");
assert.deepEqual(writes[1],["calsync.language","en"]);
assert.equal(JSON.stringify(strip(M)),before);
assert.equal(requests.length,0);
''')

    def test_dictionary_parity_placeholders_and_referenced_keys(self):
        dictionary = json.JSONDecoder().raw_decode(SCRIPT.split("const I18N = ", 1)[1])[0]
        self.assertEqual(set(dictionary["en"]), set(dictionary["zh"]))
        keys = set(re.findall(r'\bt\("([a-z_0-9]+)"', SCRIPT))
        keys.update(re.findall(r'data-i18n(?:-aria-label)?="([a-z_0-9]+)"', PAGE))
        self.assertLessEqual(keys, set(dictionary["en"]))
        for key, en in dictionary["en"].items():
            with self.subTest(key=key):
                self.assertTrue(en.strip())
                self.assertTrue(dictionary["zh"][key].strip())
                self.assertEqual(set(re.findall(r"\{([A-Za-z0-9_]+)\}", en)), set(re.findall(r"\{([A-Za-z0-9_]+)\}", dictionary["zh"][key])))
        self.node('''
for (const lang of ["en","zh"]) {
  language=lang;
  for (const key of Object.keys(I18N[lang])) {
    const values=Object.fromEntries([...I18N[lang][key].matchAll(/\\{([A-Za-z0-9_]+)\\}/g)].map(m=>[m[1],"value"]));
    assert.ok(!/\\{([A-Za-z0-9_]+)\\}/.test(t(key,values)),key);
  }
}
assert.throws(()=>t("nonexistent_key"), /Missing translation/);
''')

    def test_preview_chips_and_confirm_gates_in_both_languages(self):
        self.node('''
fixture();
const rows = ["mode-change","unconfigured","new","stop"].map(state=>({kind:"a",name:"A-Fresh",target:"a",state,"+o":2}));
rows.push({kind:"sync",name:"B-Fresh",target:"b@example.com",will_create:true,acl_error:"Google A 未共享给 calsync"});
for (const lang of ["en","zh"]) {
  language=lang;
  const table=previewTable(rows).textContent;
  for (const key of ["mode_change","unconfigured","new","stopping","will_create","b_primary","google_not_shared"]) assert.ok(table.includes(t(key)),key);
  assert.ok(table.includes("+o=2"));
  S.draft={id:1, body:emptyBody(), preview:{rows:[], errors:[], confirm_disabled:true}};
  assert.equal(button(draftCard(),t("confirm")).disabled,true);
  S.draft.preview.confirm_disabled=false;
  assert.ok(!button(draftCard(),t("confirm")).disabled);
  S.draft.preview.errors=["Fresh：缺 Google A 日历 ID"];
  assert.equal(button(draftCard(),t("confirm")).disabled,true);
  assert.ok(button(draftCard(),t("confirm")).getAttribute("title").includes(serverText("Fresh：缺 Google A 日历 ID")));
  S.draft.preview=null;
  assert.equal(button(draftCard(),t("confirm")).disabled,true);
  assert.ok(draftCard().textContent.includes(t("waiting_preview")));
}
''')

    def test_server_messages_and_calendar_names_are_preserved(self):
        self.node('''
fixture();
const calendar="Google A 未共享给 calsync";
for (const lang of ["en","zh"]) {
  language=lang;
  assert.equal(serverText(calendar+"：缺 Google A 日历 ID"),calendar+(lang==="zh"?"：":": ")+t("missing_google_id"));
  assert.equal(serverText("duplicate calendar: "+calendar),(lang==="zh"?"日历重复：":"Duplicate calendar: ")+calendar);
  assert.equal(serverText("ApplyError: ACL 未就绪，不能确认；请修复共享后重新预演"),"ApplyError: "+t("server_acl_not_ready"));
  assert.ok(!serverText("Google 有 12 条未标记原生日程，可能由外部管理；双向会将其同步到 Outlook，请确认该日历适合双向同步").includes("{1}"));
  assert.equal(serverText("Provider: 未知服务错误"),"Provider: 未知服务错误");
  for (const [regex,key] of SERVER_MESSAGES) assert.ok(I18N[lang][key],key);
  M.calendars=[{name:calendar,a_mode:"off",google_id:"",b_merge:false}];
  assert.ok(bCard().textContent.includes(calendar));
  assert.ok(rowLabel({kind:"a",name:"A-"+calendar,target:"a"}).includes(calendar));
  assert.equal(strip(M).calendars[0].name,calendar);
}
language="en";
assert.equal(serverText("Google A 未共享给 calsync"),"Google A not shared with calsync");
assert.ok(serverText("Google 有 12 条未标记原生日程，可能由外部管理；双向会将其同步到 Outlook，请确认该日历适合双向同步").includes("12 unmarked native events"));
language="zh";
assert.equal(serverText("already queued"),"已在排队中");
assert.equal(serverText("no preview yet"),"尚无预演结果");
''')

    def test_full_render_has_no_missing_keys_or_chinese_english_chrome(self):
        self.node('''
fixture();
M.calendars=[{name:"Fresh",a_mode:"two-way",google_id:"",b_merge:true}];
M.mirrors=[{name:"Cloud",icloud:"Cloud",outlook:true,outlook_name:"Cloud copy",a:"",_wantA:true,b:false}];
S.subs=[{id:"unused",label:"Unused",created_at:100}];
S.draft={id:2, body:strip(M),preview_at:100,preview:{errors:["ApplyError: ACL 未就绪，不能确认；请修复共享后重新预演"],rows:[{kind:"a",name:"A-Fresh",target:"g",state:"precheck",acl_error:"缺 Google A 日历 ID",warning:"Google 有 12 条未标记原生日程，可能由外部管理；双向会将其同步到 Outlook，请确认该日历适合双向同步"}]}};
S.cleanups=[{kind:"sync",name:"B-Fresh",target:"b@example.com",status:"failed",result:JSON.stringify({error:"Google A 未共享给 calsync"})}];
S.history=[{id:1,status:"failed",created_at:100,result:{errors:["Fresh：Google A 未共享给 calsync"]}}];
S.inventory.last_run={ok:false,at:900,errors:["Fresh：缺 Google A 日历 ID"]};
notice="settings_changed";
for (const lang of ["en","zh"]) {
  setLanguage(lang);
  const text=nodes.app.textContent;
  assert.ok(!text.includes("undefined"));
  assert.ok(!text.includes("Missing translation"));
  assert.ok(!/\\{[a-z_0-9]+\\}/.test(text));
  if (lang==="en") assert.ok(!/[\\u4e00-\\u9fff]/.test(text),text);
  const modes=descendants(nodes.app).filter(el=>el.tag==="option").slice(-4);
  assert.deepEqual(modes.map(el=>el.value),["off","g2o","o2g","two-way"]);
}
''')

    def test_save_and_confirm_payloads_are_language_independent(self):
        self.node('''
fixture();
M.calendars=[{name:"工作",a_mode:"g2o",google_id:"id@group.calendar.google.com",b_merge:true}];
const expected=strip(M);
fetch=async (path,options)=> {requests.push([path,JSON.parse(options.body)]);return {ok:true,json:async()=>({})};};
load=async()=>{};
setLanguage("zh");
nodes.savebtn.events.click.call(nodes.savebtn);
await new Promise(resolve=>setImmediate(resolve));
assert.deepEqual(requests.shift(),["/api/draft",{base:null,body:expected}]);
S.draft={id:7,body:expected,preview:{errors:[],rows:[]}};
button(draftCard(),t("confirm")).events.click({target:new Element("button")});
await new Promise(resolve=>setImmediate(resolve));
assert.deepEqual(requests.shift(),["/api/confirm",{rev:7}]);
assert.equal(requests.length,0);
''')

    def test_old_format_applied_shows_save_bar_for_migration(self):
        self.node('''
fixture();
S.inventory.current={calendars:[{name:"Work",google_id:"w@group.calendar.google.com",a_mode:"g2o"}]};
const old={id:2,body:{b_merge:["Work"],mirrors:[]}};
const fresh={id:3,body:{calendars:[{name:"Work",google_id:"w@group.calendar.google.com",a_mode:"g2o",b_merge:true}],mirrors:[]}};
// old-format applied, clean, no draft: bar visible with migration message, save posts new format
S.applied=old; M=fromBody(old.body); render();
assert.equal(dirty(),false);
assert.equal(nodes.bar.hidden,false);
assert.equal(nodes.savebtn.disabled,false);
assert.equal(nodes.barmsg.textContent,t("migrate_format"));
setLanguage("zh");
assert.equal(nodes.barmsg.textContent,I18N.zh.migrate_format);
setLanguage("en");
fetch=async (path,options)=> {requests.push([path,JSON.parse(options.body)]);return {ok:true,json:async()=>({})};};
load=async()=>{};
nodes.savebtn.events.click.call(nodes.savebtn);
await new Promise(resolve=>setImmediate(resolve));
assert.deepEqual(requests.shift(),["/api/draft",{base:2,body:fresh.body}]);
// old-format applied but a draft or confirmed lock exists: no migration bar
S.applied=old; S.draft={id:4,body:fresh.body}; M=fromBody(fresh.body); render();
assert.equal(nodes.bar.hidden,true);
S.draft=null; S.confirmed={id:4,body:fresh.body}; M=fromBody(old.body); render();
assert.equal(nodes.bar.hidden,true);
S.confirmed=null;
// new-format applied, clean: hidden (no regression)
S.applied=fresh; M=fromBody(fresh.body); render();
assert.equal(nodes.bar.hidden,true);
// dirty: visible with unsaved message, for both formats
M.calendars[0].a_mode="o2g"; render();
assert.equal(nodes.bar.hidden,false);
assert.equal(nodes.barmsg.textContent,t("unsaved"));
S.applied=old; render();
assert.equal(nodes.bar.hidden,false);
assert.equal(nodes.barmsg.textContent,t("unsaved"));
''')

    def test_toggle_waits_for_pending_write_without_recreating_action_buttons(self):
        self.node('''
fixture(); render();
let resolveResponse;
fetch=()=>new Promise(resolve=>{resolveResponse=resolve;});
const request=call("/api/confirm",{rev:9});
assert.equal(nodes["lang-zh"].disabled,true);
const originalChildren=nodes.app.children;
setLanguage("zh");
assert.equal(language,"en");
assert.equal(nodes.app.children,originalChildren);
resolveResponse({ok:true,json:async()=>({ok:true})});
await request;
assert.equal(nodes["lang-zh"].disabled,false);
setLanguage("zh");
assert.equal(language,"zh");
fetch=async()=>({ok:false,json:async()=>({error:"internal error"})});
await assert.rejects(call("/api/draft",{body:strip(M)}),/internal error/);
assert.equal(nodes["lang-en"].disabled,false);
''')

    def test_toggle_between_post_and_reload_resolution(self):
        self.node(''' 
for (const action of ["save", "discard", "confirm"]) {
  fixture(); language="en";
  S.draft={id:9,body:emptyBody(),preview:{errors:[],rows:[]}};
  render();
  const nextState=clone(S);
  if (action==="confirm") {nextState.confirmed=nextState.draft; delete nextState.draft;}
  if (action==="discard") delete nextState.draft;
  let resolvePost, resolveLoad;
  fetch=(path,options)=> {
    requests.push([path,options]);
    return new Promise(resolve=>{if (options.method==="POST") resolvePost=resolve; else resolveLoad=resolve;});
  };
  const confirmButton=button(nodes.app,t("confirm"));
  if (action==="save") nodes.savebtn.events.click.call(nodes.savebtn);
  else {
    const el=button(nodes.app,t(action));
    el.events.click({target:el});
  }
  resolvePost({ok:true,json:async()=>({ok:true})});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(pendingWrites,0);
  assert.equal(pendingLoads,1);
  assert.equal(typeof resolveLoad,"function");
  assert.equal(nodes["lang-zh"].disabled,true);
  if (action!=="confirm") assert.equal(M,null);
  const originalChildren=nodes.app.children, previousWrites=writes.length, requestCount=requests.length;
  setLanguage("zh");
  nodes["lang-zh"].events.click();
  assert.equal(language,"en");
  assert.equal(writes.length,previousWrites);
  assert.equal(nodes.app.children,originalChildren);
  assert.equal(button(nodes.app,t("confirm")),confirmButton);
  if (action==="confirm") assert.equal(confirmButton.disabled,true);
  assert.equal(requests.length,requestCount);
  resolveLoad({ok:true,json:async()=>nextState});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(pendingLoads,0);
  assert.equal(nodes["lang-zh"].disabled,false);
  setLanguage("zh");
  assert.equal(language,"zh");
  assert.ok(M);
  if (action==="confirm") assert.equal(button(nodes.app,t("confirm")),undefined);
}
''')

    def test_failed_reload_releases_language_guard(self):
        self.node('''
fixture(); render();
let resolveLoad;
fetch=async(path,options)=> options.method==="POST" ? {ok:true,json:async()=>({})} :
  new Promise(resolve=>{resolveLoad=resolve;});
nodes.savebtn.events.click.call(nodes.savebtn);
await new Promise(resolve=>setImmediate(resolve));
assert.equal(M,null);
setLanguage("zh"); assert.equal(language,"en");
resolveLoad({ok:false,status:503,json:async()=>{throw Error("not JSON");}});
await new Promise(resolve=>setImmediate(resolve));
assert.equal(pendingLoads,0);
assert.equal(nodes["lang-zh"].disabled,false);
setLanguage("zh");
assert.equal(nodes.app.textContent,"加载失败：HTTP 请求失败（状态码 503）");
''')

    def test_review_diagnostics_are_anchored_and_prefix_tolerant(self):
        self.node('''
fixture();
const name="Work: Google A 未共享给 calsync $& {1}";
for (const lang of ["en","zh"]) {
  language=lang;
  for (const [message,key] of [["bad subscription id","server_named_bad_subscription"],["invalid A mode","server_named_invalid_mode"]]) {
    const expected=t(key,{1:name});
    assert.equal(serverText(name+": "+message),expected);
    assert.equal(serverText("ApplyError: "+name+": "+message),"ApplyError: "+expected);
    assert.equal(serverText(name+": "+message+" extra"),name+": "+message+" extra");
  }
  for (const suffix of [": bad subscription id", ": invalid A mode"]) {
    assert.equal(serverText("Outlook calendar name is ambiguous: "+name+suffix),t("server_outlook_ambiguous",{1:name+suffix}));
    assert.equal(serverText("config page shows version #8 in effect but this machine has #7; check /managed"+suffix),t("server_config_version",{1:"8",2:"7",3:"/managed"+suffix}));
  }
  const ambiguous="Outlook calendar name is ambiguous: '"+name+"'";
  assert.equal(serverText(ambiguous),t("server_outlook_ambiguous",{1:"'"+name+"'"}));
  assert.equal(serverText(name+": LookupError: "+ambiguous),t("named_diagnostic",{name,message:"LookupError: "+t("server_outlook_ambiguous",{1:"'"+name+"'"})}));
  for (const rev of ["7","None"]) {
    const path="/home/user/managed: keep {1} $&";
    assert.equal(serverText("config page shows version #8 in effect but this machine has #"+rev+"; check "+path),t("server_config_version",{1:"8",2:rev,3:path}));
  }
  const reason=name+": safety guard";
  assert.equal(serverText(reason+"; skipped (run with --force after checking)"),t("server_skipped_force",{1:reason}));
  assert.equal(serverText("LookupError: "+ambiguous+"; skipped (run with --force after checking)"),t("server_skipped_force",{1:"LookupError: "+t("server_outlook_ambiguous",{1:"'"+name+"'"})}));
  assert.equal(serverText("HTTP 502"),t("server_http_status",{1:"502"}));
  for (const message of ["prefix HTTP 502","HTTP 502 extra","HTTP 50",name+": ValueError: provider detail", "bad subscription id extra"]) assert.equal(serverText(message),message);
}
fetch=async()=>({ok:false,status:504,json:async()=>({})});
await assert.rejects(call("/api/state"),e=>serverText(e.message)===t("server_http_status",{1:"504"}));
''')

    def test_localized_punctuation_in_preview_cleanup_and_instructions(self):
        self.node(r'''
fixture();
M.mirrors=[{name:"Cloud",icloud:"Cloud",outlook:true,a:"",_wantA:true,b:false}];
const row={kind:"sync",name:"B-Work",target:"g",error:"bad subscription id"};
S.draft={id:1,body:emptyBody(),preview:{rows:[row],errors:["invalid A mode"]}};
S.cleanups=[{...row,status:"done",result:JSON.stringify({deleted:2})}];
for (const lang of ["en","zh"]) {
  language=lang;
  const label=lang==="zh" ? "Outlook「Work」→ Google A" : "Outlook “Work” → Google A";
  assert.equal(rowLabel(row),label);
  const rowError=t("named_diagnostic",{name:label,message:serverText(row.error)});
  const card=draftCard();
  assert.ok(card.textContent.includes(rowError));
  assert.equal(button(card,t("confirm")).getAttribute("title"),serverText("invalid A mode")+t("error_separator")+rowError);
  assert.ok(leftCard().textContent.includes(t("named_diagnostic",{name:label,message:t("deleted_count",{count:2})})));
  assert.ok(museCard().textContent.includes(lang==="zh" ? '1.「Cloud」\n   calendars.insert：' : '1. “Cloud”\n   calendars.insert:'));
}
''')

    def test_load_error_and_loading_shell_switch_languages(self):
        self.node('''
setLanguage("zh"); assert.equal(staticNodes[1].textContent,"加载中…");
fetch=async()=>{throw Error("internal error")};
await load();
assert.equal(nodes.app.textContent,"加载失败：服务器内部错误");
setLanguage("en");
assert.equal(nodes.app.textContent,"Loading failed: internal error");
assert.equal(nodes.savebtn.textContent,"Save and preview");
''')


if __name__ == "__main__":
    unittest.main()
