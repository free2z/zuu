import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let server;
let render;

before(async () => {
  server = await createServer({
    appType: "custom",
    logLevel: "silent",
    server: { middlewareMode: true },
  });
  ({ render } = await server.ssrLoadModule("svelte/server"));
});

after(async () => {
  await server?.close();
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
