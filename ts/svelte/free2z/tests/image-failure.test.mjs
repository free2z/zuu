import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server;
let imageFailure;
let render;

before(async () => {
  server = await createServer({
    appType: "custom",
    logLevel: "silent",
    server: { middlewareMode: true },
  });
  ({ imageFailure } = await server.ssrLoadModule(
    "/src/lib/utils/image-failure.ts",
  ));
  ({ render } = await server.ssrLoadModule("svelte/server"));
});

after(async () => {
  await server?.close();
});

function image(state) {
  return Object.assign(new EventTarget(), state);
}

test("an image that failed before its listener existed is reported at once", () => {
  let failures = 0;
  const failed = () => (failures += 1);
  const src = "https://free2z.cash/a.png";

  imageFailure(image({ src, complete: true, naturalWidth: 0 }), failed);
  assert.equal(failures, 1);

  // Loaded, still loading, and no picture at all are not failures.
  imageFailure(image({ src, complete: true, naturalWidth: 10 }), failed);
  imageFailure(image({ src, complete: false, naturalWidth: 0 }), failed);
  imageFailure(image({ src: "", complete: true, naturalWidth: 0 }), failed);
  assert.equal(failures, 1);

  const later = image({ src, complete: false, naturalWidth: 0 });
  const { destroy } = imageFailure(later, failed);
  later.dispatchEvent(new Event("error"));
  assert.equal(failures, 2);
  destroy();
  later.dispatchEvent(new Event("error"));
  assert.equal(failures, 2);
});

test("server markup carries no inline load or error handler", async () => {
  const props = { src: "/a.png", alt: "Cover", loading: "lazy" };
  for (const [name, componentProps] of [
    ["SmoothImage", props],
    ["FeaturedImageFrame", props],
    ["ZPageHeroMedia", props],
    [
      "LiveRail",
      {
        streams: [
          { username: "alice", meeting_type: "broadcast", avatar: "a" },
        ],
        imageUrl: () => "/a.png",
        modeLabel: () => "Free",
        ariaLabel: () => "alice is live",
      },
    ],
  ]) {
    const { default: component } = await server.ssrLoadModule(
      `/src/lib/components/${name}.svelte`,
    );
    const { body } = render(component, { props: componentProps });
    assert.match(body, /<img\b/, name);
    assert.doesNotMatch(body, /<[^>]*\son\w+=/, name);
  }
});
