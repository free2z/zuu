import { defineParams } from "@sveltejs/kit/params";
import { match } from "./params/storytimeLegacyCreator.ts";
import { match as matchUuid } from "./params/uuid.ts";

export const params = defineParams({
  storytimeLegacyCreator: (segment: string) =>
    match(segment) ? segment : undefined,
  uuid: (segment: string) => (matchUuid(segment) ? segment : undefined),
});
