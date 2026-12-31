/**
 * The server's answer to a failed request: status, headers and data.
 * `undefined` when there was no answer.
 */
export function answerOnly(failure: any) {
    const response = failure?.response ?? failure;
    if (response?.status === undefined) return undefined;
    const { status, statusText, data, headers } = response;
    return { status, statusText, data, headers };
}

export function rejectWithAnswer(failure: any): Promise<never> {
    return Promise.reject(answerOnly(failure));
}
