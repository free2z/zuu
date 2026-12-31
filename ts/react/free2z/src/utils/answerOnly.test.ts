import { answerOnly, rejectWithAnswer } from "./answerOnly";

const response = {
  status: 400,
  statusText: "Bad Request",
  data: { detail: "No." },
  headers: { "retry-after": "5" },
  config: { data: '{"field":"typed"}' },
  request: {},
};
const answer = {
  status: 400,
  statusText: "Bad Request",
  data: { detail: "No." },
  headers: { "retry-after": "5" },
};

test("a failure or a response is reduced to the server's answer", () => {
  expect(answerOnly({ response, config: response.config })).toEqual(answer);
  expect(answerOnly(response)).toEqual(answer);
  expect(answerOnly(answer)).toEqual(answer);
});

test("a request that got no answer rejects with nothing", async () => {
  const failure = Object.assign(new Error("Network Error"), {
    config: response.config,
  });
  await expect(rejectWithAnswer(failure)).rejects.toBeUndefined();
  await expect(rejectWithAnswer(undefined)).rejects.toBeUndefined();
});
