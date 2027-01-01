// sw.js: the "service worker", a small helper the browser runs in the
// background for this site. It is what makes the site work like an app:
//   - it saves the basic pages and files the first time you visit,
//   - it saves each essay or PDF you open, so it opens again with no internet,
//   - and when you are offline and ask for a page you never opened,
//     it shows /offline.html instead of the browser's error page.
//
// It must live at the root of the site (/sw.js) so it can look after every
// page under "/". js/site.js is what asks the browser to start it.
//
// HOW UPDATES WORK (please read before changing this file):
// GitHub Pages tells browsers to keep files for about 10 minutes, and we
// cannot change that. The reliable way to push an update to people who
// installed the app is to change VERSION below (for example to
// 'v2-20261020'). The browser notices sw.js changed, installs the new
// version, and the "activate" step deletes the old saved copies.
// Rule of thumb: change VERSION whenever you change the files in SHELL_FILES,
// or whenever you want everyone to get fresh copies right away.

const VERSION = "v205-20270101"; // v205: PR #242 Straw, Bricks, and the Prayer Moshe Brought Back (new page); v204: PR #241 Wave 30 (3 essays + Psalms 65 and 66, 5 new pages + PDFs); v203: PR #238 12 printable PDFs rebuilt without poll figures (links, fonts and last pages restored); v202: PRs #236/#237 poll figures removed from 16 pages + scripts/test files kept off the site (clears cached old essay/PDF copies); v201: PR #233 Wave 16 (3 expanded papers + 5 Library essays, 8 new pages + PDFs); v194: PR #222 (Two Sticks, One Hand: The Haftarah of Vayigash); v193: PRs #215-#221 (Brazil title, Zot Chanukah, SEO fixes, hub wording & Torah banner); v192: Brazil Knocks Again: A Note, a Test, and Vayigash (new page + PDF + share image); v191: Guilty Before My Father shorter description (meta, og, JSON-LD, Writing list) (#212); v190: Ten Brothers, One Errand (new page + PDF + share image; opening quote mark in the Sources line fixed on the page and PDF) (#211); v189: Not on the Road (new page + PDF + share image; v187 reserved for held PR #211, v188 for held PR #212); v186: Guilty Before My Father (new page + PDF + share image); v185: Count the Gifts dateModified 2026-12-13 and Night 5 line in the PDF (held PR); v184: Not I (new page + PDF + share image; JNS quote mark and description fixed); v183: Brothers meta, og and JSON-LD descriptions say "signed", matching body line 107 (v182 reserved for Not I PR #206); v181: Brothers body line back to "On Tuesday his party signed." (revert of #204 body line); Low Enough PDF byline Thursday, 3 December 2026; v180: Count the Gifts Night 5 wording, counting Shelumiel tomorrow (held PR #201); v179: The Crown That Was Not Theirs (new page + PDF + share image; v177 reserved for held PR #201); v178: Brothers body line (On Tuesday his party agreed to sign) + Low Enough visible byline to Thursday, 3 December 2026 (v177 reserved for held PR #201); v176: Rushed from the Pit + Empty of Water, Full of Snakes share images (og:image + twitter:image; v175 reserved for held PR #201); v174: share images for Count the Gifts + Integrate, Not Assimilate; Integrate title; descriptions; v173: ויריצהו Hebrew Writing page + PDF; v172: Rushed from the Pit + Empty of Water, Full of Snakes (2 new pages + PDFs); v171: Six Nights, Six Princes share image (og:image + twitter:image; v170 reserved for Rushed from the Pit PR); v169: Count the Gifts + Integrate, Not Assimilate (2 new pages + PDFs); v168: Six Nights, Six Princes (new page + PDF + image); v167: Low Enough machine dates to 2026-12-03; Forty-Eight Hands title + description; v166: Brothers wording fix (agreed to sign; reached agreement on signing); v165: When We Enforce the Law on Our Own / Operation Milestone v3 (new page + PDF); v164: Low Enough to Be Seen (new page + PDF); v163 reserved for held PR #190 Brothers wording; v162: Forty-Eight Hands v3 (new page + PDF); v161: I Am Looking for My Brothers v3 (new page + PDF); v160: Let Him Fight Me First title tag; v159: dead-link fixes (Press TV unlinked; Ritual_Baths, Service_on_Yom_Kippur, TheTorah Machpelah, WaPo 2009); v158: Let Him Fight Me First (new page + PDF); v157: SEO fixes (Guarded on the Way lastmod; Wine in the Cask, Oak of Weeping and Right Behind Us title tags; Oak and Right Behind Us descriptions; Oak Hebcal link; dead source links; 28 Nov dates on six pages); v156: Right Behind Us v3 (new page + PDF); v155: Seven pieces, 28 Nov 2026 (A Grave by the Road; This Time I Will Thank; On the Word of Two Witnesses; The Maggid of Yerushalayim; Peace in the House Comes First; A Man Found Him; Eight Lights, Eight Questions; new pages + PDFs); v154: The Oak of Weeping (new page + PDF); v153: Enough Votes, or Everything It Needs (new page + PDF); v152: The Wine in the Cask (new page + PDF); v151: Go Up to Bethel (new page + PDF); v150: At the Pace of the Children (new page + PDF); v149: Who Decides: toi.li/TaDq0I in the "Not opened" paragraph is plain text, not a link; v148: Who Decides When the Threat Is "Immediate"? (new page + PDF); v147: Yud-Tes Kislev booklet, Vayeshev booklet, Chanukah lighting guide and kids' table (4 new pages + PDFs); v146: Guarded on the Way description, sitemap lastmod for Both Fears and The Field and the House; v145: Both Fears (new page + PDF); v144: Tehillim 55: Padah Veshalom (new page + PDF + card); v143: Tehillim 51: Chaneini (new page + PDF + card); v142: Whole on the Road: Vayishlach Week (new page + PDF + card); v141: Guarded on the Way (new page + PDF + cover image); v140: Circumcise Your Heart added to the Writing index (dated 31 Aug) ; v139: Circumcise Your Heart browser tab title; v138: RSS feed auto-build check (feed.xml regenerated with The Field and the House; CI fails if stale); v137: Circumcise Your Heart G-d rebuild (title, 17 G-d changes, PDF); v136: The Field and the House (new page + PDF); v135: Schema markup upgrade (Person, BlogPosting, BreadcrumbList, hubs); v134: canonical tags on 17 EN+HE election hub and map pages; v133: G-d spelling on English pages and old-domain link fix; v132: SEO/AEO structured data, canonicals, share tags, hreflang, sitemap lastmod, RSS feed; v131: companion links between The Garments of Esav and Hear, My People: Psalm 81; v130: default share image for pages without one; v129: remove /stage4/ course pages and Course nav link; v128: remove five raw writing/*.md files served live; v127: Wherefore Do I Live? (new English writing page); v121: 18 Oct archive batch merged (PR #79: 20 English + 5 Hebrew pages + PDFs); v120: weekly cover and subtitle on The Garments of Esav, the Voice of Yaakov; v119: The Garments of Esav, the Voice of Yaakov + Hear, My People: Psalm 81 and the Blind Father (new pages + PDFs); v118: 12 Nov site batch merged onto v117 (LinkedIn booklet excerpts, Kislev X Article, three 10 Nov booklets); v117: Not to Another Place + The Voice and the Hands (new pages + PDFs; PR #151 (v115) must be re-bumped to v118 or above if this merges first); v116: Hebrew name of G-d on Hoshana Rabbah 5787 (Devarim 33:27) and the Hoshana Rabbah and If They Were Wise PDFs; v115: Site batch 12 Nov 2026, seven LinkedIn booklet excerpts, Kislev X Article, three 10 Nov booklets, and social links on pages already live; v114: PR #139 one H1 per essay; v113: Hebrew name of G-d replaced on If They Were Wise; v109: Kislev as the Architecture of Completion (new page + PDF); v108: Seven Days PDF replaced with the 10 November v5 text, and the swearing-in sentence set to the past tense; v107: Nothing Has Happened Yet (new page + PDF) re-bumped above main v106; v106: X Article link on Chayei Sarah: The Life That Continues (v105 reserved for PR #147; v104 reserved for PR #141); v105: Nothing Has Happened Yet (new page + PDF; v104 reserved for PR #141 Seven Days); v103: X and X Article links on Buying the Cave in Public and Clear Title, and the X post link on Chayei Sarah: The Life That Continues (no X Article there; none confirmed); v102: three Chayei Sarah essays, Buying the Cave in Public + Clear Title + The Life That Continues (new pages + PDFs); v101: Context as Covenant X post link; v100: The 3.25% Line (new page + PDF; v99 reserved for PR #141 two essays); v98: Context as Covenant (new page + PDF; v97 reserved for PR #141 two essays); v96: Hasbara Grifters, A Covenantal-Republican Critique (new page + PDF; v94 skipped, v95 reserved for PR #139 SEO H1 fixes); v93: Every Faction, One Clock (new page + PDF v2); v92: Always Listen to Sarah, Read the thread on X link (v91 reserved for Every Faction); v90: A Morsel of Bread (new page + PDF); v89: The Government That Stays (new page + PDF); v88: Vayera batch, four papers (new pages + PDFs; v87 reserved for PR #107); v86: From Notebooks to Ballots (new page + PDF; old /essays/ URL now redirects); v85: Pray for Avimelech (new page + PDF); v84: re-bump above main v81 after #130 merged; v80: One in Nine Isn't Here (new pages + PDFs); v74: 4.89 Million by Six O'Clock (new page + PDF; v73 reserved for PR #116 After 22:00); v72: Seven and a Half Million Who? (new page + PDF); v71: As One Who Jests + Where Does a Lost Vote Go? + 4,085,075 by Four O'Clock (new pages + PDFs); v70: One Slip, Blue Pen + 3,290,480 by Two O'Clock (new pages + PDFs); v69: add "I encourage all eligible voters to vote." before the credit line on Who Sits in the Gate + If Only My People Would Listen (pages + PDFs); v68: The Angels Waited Until Evening (new page + PDF; v67 reserved for PR #116 After 22:00); v66: The Well on the Table (new page + PDF; v65 reserved for PR #116 After 22:00); v64: Who Sits in the Gate + If Only My People Would Listen (new pages + PDFs; v63 reserved for PR #116 After 22:00); v62: The Count Speaks Brazil challenge wording (page + PDF); v61: Three Times Hineni (new page); v60: Restricted Operations (new page); v59: Before You Share (new page); v58: The Count Speaks (new page); v57: Quote Him Exactly (new page); v56: The Seat Between Two Lists (new page); v55: Brazil Counts Tonight result update (page + PDF); v52: Always Listen to Sarah (new page); v51: poll blackout, Hebrew poll figures paused and poll data files offline; v50: poll blackout, poll figures paused on Israel 2026 and threshold pages; v49: How Votes Become Seats (election explainer deck, new page); v48: The Share of the Ones Who Guarded the Baggage (new page); v47: Step Outside the Forecast (new page); v46: Media, Memory, and Covenantal Accountability (new page); v45: AI as Ordered Force Multiplier under the Human Yes-Gate (new page); v44: Interest, Not Altar (Riyadh toll 13, Dammam strike, GCC/UAE statements); v43: Riyadh toll figures (Grok 16:10 figure patch) on both Hormuz pages; v42: Houthi claim line on Dual Title over Hormuz and Strait as Uncovenanted Power; v41: Digital Hafatzat HaMayanot (new page); v40: Critical Social Justice's Inconvenient Misfit (PR #70); v39: Hebrew One Bus, One Big Question (PR #67); v38: The Strait as Uncovenanted Power (22 Oct update note); v37: The Dual Title over Hormuz (new page, image); v36: Count to Sixty-One (new page); v35: Day in Court Before the Permit (new page); v34: The Last Barrier (PR #72); v33: The Cauldron and the Covenant (PR #65); v32: Following the Money (PR #69); v31: No Better Parshas for Election Weeks (PR #87); v30: The Inverted Bow (PR #68); v29: Standing Together (PR #64); v28: The Number That Will Not Close (PR #62); v27: Tending the Shire (PR #63); v26: Interest, Not Altar (PR #71); v25: The Branded Bus and the Brit (PR #66); v24: Hebrew Leaders and Dwarfs (PR #61); v23: OG share cards (v22 diagram; v21 essay; v20 reserved for PR #79)

// Two "caches" (named boxes of saved files). The names include VERSION,
// so a new version gets fresh boxes and the old ones can be thrown away.
const SHELL_CACHE = "shell-" + VERSION;     // the basic files, saved at install
const RUNTIME_CACHE = "runtime-" + VERSION; // pages, essays and PDFs saved as you read

// How many pages/essays/PDFs to keep in the runtime box. When there are
// more than this, the oldest saved ones are removed first.
const RUNTIME_MAX_ENTRIES = 60;

// The "app shell": what we save straight away at install time.
const SHELL_FILES = [
  "/",
  "/writing/",
  "/offline.html",
  "/css/styles.css",
  "/js/site.js",
  "/manifest.webmanifest",
  "/favicon.png",
  "/images/favicon.png",
  "/images/aryeh.jpg", // the homepage photo (about 60 KB)
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/icon-maskable-512.png",
  "/icons/apple-touch-icon-180.png",
];

// ---------------------------------------------------------------------------
// 1. INSTALL: runs once per VERSION. Save the shell files.
// ---------------------------------------------------------------------------
self.addEventListener("install", function (event) {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then(function (cache) {
        // cache: "reload" skips the browser's own short-term copy, so we
        // save what is really on the server right now.
        return cache.addAll(
          SHELL_FILES.map(function (url) {
            return new Request(url, { cache: "reload" });
          })
        );
      })
      // Take over straight away instead of waiting for every tab to close.
      .then(function () {
        return self.skipWaiting();
      })
  );
});

// ---------------------------------------------------------------------------
// 2. ACTIVATE: runs after install. Delete boxes from older versions,
//    then start looking after pages that are already open.
// ---------------------------------------------------------------------------
self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches
      .keys()
      .then(function (names) {
        return Promise.all(
          names
            .filter(function (name) {
              return name !== SHELL_CACHE && name !== RUNTIME_CACHE;
            })
            .map(function (name) {
              return caches.delete(name);
            })
        );
      })
      .then(function () {
        return self.clients.claim();
      })
  );
});

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

// Keep the runtime box small: remove the oldest entries beyond the limit.
// (Entries are listed in the order they were saved, oldest first.)
function trimCache(cacheName, maxEntries) {
  return caches.open(cacheName).then(function (cache) {
    return cache.keys().then(function (keys) {
      const extra = keys.length - maxEntries;
      if (extra <= 0) return;
      return Promise.all(
        keys.slice(0, extra).map(function (request) {
          return cache.delete(request);
        })
      );
    });
  });
}

// Only save complete, successful answers from our own site.
// (Status 200 only: not 404 pages, not partial "206" PDF pieces.)
function isSaveable(response) {
  return response && response.status === 200 && response.type === "basic";
}

// Save a copy of a response in a box (and trim the runtime box).
function saveCopy(cacheName, request, response) {
  if (!isSaveable(response)) return Promise.resolve();
  const copy = response.clone();
  return caches.open(cacheName).then(function (cache) {
    return cache.put(request, copy).then(function () {
      if (cacheName === RUNTIME_CACHE) {
        return trimCache(RUNTIME_CACHE, RUNTIME_MAX_ENTRIES);
      }
    });
  });
}

// The offline page, for when there is no network and nothing saved.
function offlinePage() {
  return caches.match("/offline.html");
}

// STRATEGY A: "network first" (used for ordinary pages).
// Try the internet. If it answers, show that and save a copy.
// If the internet fails, show the saved copy, or else offline.html.
function networkFirst(event) {
  const request = event.request;
  return fetch(request)
    .then(function (response) {
      event.waitUntil(saveCopy(RUNTIME_CACHE, request, response));
      return response;
    })
    .catch(function () {
      // ignoreSearch: "/?source=pwa" (the app's start page) matches "/".
      return caches.match(request, { ignoreSearch: true }).then(function (saved) {
        return saved || offlinePage();
      });
    });
}

// STRATEGY B: "stale while revalidate" (used for essays, PDFs, CSS and JS).
// If we have a saved copy, show it right away (fast, and works offline),
// and quietly fetch a fresh copy in the background for next time.
// If nothing is saved yet, wait for the internet.
function staleWhileRevalidate(event, cacheName) {
  const request = event.request;
  return caches.match(request).then(function (saved) {
    const fresh = fetch(request)
      .then(function (response) {
        return saveCopy(cacheName, request, response).then(function () {
          return response;
        });
      })
      .catch(function () {
        return null; // offline: we just keep the saved copy
      });

    if (saved) {
      // Let the background update finish even after we have answered.
      event.waitUntil(fresh);
      return saved;
    }
    return fresh.then(function (response) {
      if (response) return response;
      // Offline and never saved: for a page, show offline.html.
      if (request.mode === "navigate") return offlinePage();
      return Response.error();
    });
  });
}

// ---------------------------------------------------------------------------
// 3. FETCH: runs for every request a page makes. Decide what to do.
// ---------------------------------------------------------------------------
self.addEventListener("fetch", function (event) {
  const request = event.request;

  // Only plain "GET" requests (reading). Anything else goes straight through.
  if (request.method !== "GET") return;

  const url = new URL(request.url);

  // Other websites (Font Awesome on cdnjs, Substack, X...) are left alone:
  // the browser fetches them normally. That means Font Awesome icons may
  // not show while offline; the text labels still do. (Self-hosting the
  // icons is planned for phase 2.)
  if (url.origin !== self.location.origin) return;

  // Partial downloads ("Range" requests, used by some PDF viewers) are left
  // to the network; we only ever save whole files.
  if (request.headers.has("range")) return;

  const path = url.pathname;

  // PDFs anywhere on the site (e.g. /printables/... or /writing/...).
  if (path.toLowerCase().endsWith(".pdf")) {
    event.respondWith(staleWhileRevalidate(event, RUNTIME_CACHE));
    return;
  }

  // Essays: /writing/<something>.html
  if (path.startsWith("/writing/") && path.endsWith(".html")) {
    event.respondWith(staleWhileRevalidate(event, RUNTIME_CACHE));
    return;
  }

  // Every other page the reader opens (homepage, About, Torah...).
  if (request.mode === "navigate") {
    event.respondWith(networkFirst(event));
    return;
  }

  // Styles and scripts: show saved copy fast, refresh in the background.
  if (path.endsWith(".css") || path.endsWith(".js")) {
    event.respondWith(staleWhileRevalidate(event, SHELL_CACHE));
    return;
  }

  // Anything else (images, icons, the manifest): use a saved copy if we
  // have one, otherwise the network. Nothing new is saved here.
  event.respondWith(
    caches.match(request).then(function (saved) {
      return saved || fetch(request);
    })
  );
});
