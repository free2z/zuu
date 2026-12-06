import React from 'react';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from 'react-query';
import { HelmetProvider } from 'react-helmet-async';
import axios from 'axios';
import KYCPage from './KYCPage';

jest.mock('axios');
const mockNavigate = jest.fn();
const mockNotice = jest.fn();
jest.mock('../hooks/useTransitionNavigate', () => ({ useTransitionNavigate: () => mockNavigate }));
jest.mock('../state/global', () => ({ useGlobalState: (key: string) => [key === 'authStatus' ? true : {}, mockNotice] }));
jest.mock('./DragDropFileUpload', () => (props: any) => <button onClick={() => props.onFileSelect(new File(['pdf'], 'tax.pdf'))}>Upload fixture</button>);
jest.mock('./KYCIdentity', () => (props: any) => <button onClick={() => props.dispatch({ type: 'NEXT_STEP' })}>Identity done</button>);
jest.mock('./KYCLivePhotoCapture', () => (props: any) => <button onClick={() => props.dispatch({ type: 'NEXT_STEP' })}>Photo done</button>);

const http = axios as jest.Mocked<typeof axios>;
let profile: any;
let file: string | null;
let conflict: string | null;

beforeEach(() => {
    jest.clearAllMocks();
    profile = { is_us: true, is_individual: true, tax_form_version: 4, tax_form_signature: '' };
    file = null;
    conflict = null;
    http.get.mockImplementation(async (url) => ({ data: url.endsWith('user-profile') ? { ...profile } : url.endsWith('get-tax-form-file') ? { file } : { tax_form_signature: profile.tax_form_signature } }));
    http.post.mockImplementation(async (url, raw: any) => {
        if (url.endsWith('user-profile')) return { data: { ...profile, ...raw } };
        const payload = raw instanceof FormData ? Object.fromEntries(raw.entries()) : raw;
        const kind = profile.is_us ? 'W-9' : profile.is_individual ? 'W-8BEN' : 'W-8BEN-E';
        if (url.endsWith(conflict || 'never') || Number(payload.tax_form_version) !== profile.tax_form_version || payload.tax_form_classification !== kind) {
            profile.tax_form_version += 1;
            throw { response: { status: 409, data: { message: 'Review the changed form.' } } };
        }
        if (url.endsWith('upload-tax-form')) {
            file = '/private/tax.pdf';
            profile.tax_form_version += 1;
            return { data: { file_url: file, tax_form_version: profile.tax_form_version } };
        }
        if (url.endsWith('tax-form-signature')) profile.tax_form_signature = payload.tax_form_signature;
        return { data: { tax_form_signature: profile.tax_form_signature } };
    });
});

async function openToUpload() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(<QueryClientProvider client={client}><HelmetProvider><KYCPage /></HelmetProvider></QueryClientProvider>);
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Next' }));
    await screen.findByRole('button', { name: 'Upload fixture' });
    return client;
}

async function openThroughUpload() {
    const client = await openToUpload();
    fireEvent.click(screen.getByRole('button', { name: 'Upload fixture' }));
    await screen.findByText('Review and Confirm Your ' + (profile.is_us ? 'W-9' : profile.is_individual ? 'W-8BEN' : 'W-8BEN-E') + ' Form');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(await screen.findByLabelText('Type Your Full Name'), { target: { value: 'Ada' } });
    fireEvent.click(screen.getByRole('checkbox'));
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Back' })).toHaveLength(1));
    return client;
}

test.each([[true, true, 'W-9'], [false, true, 'W-8BEN'], [false, false, 'W-8BEN-E']])('shipping React intake sends the reviewed version for %s/%s', async (is_us, is_individual, kind) => {
    profile = { ...profile, is_us, is_individual };
    const client = await openThroughUpload();
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Identity done' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Photo done' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(mockNavigate).toHaveBeenCalledWith('/profile'));
    const upload = http.post.mock.calls.find(([url]) => url.endsWith('upload-tax-form'))![1] as FormData;
    expect(upload.get('tax_form_version')).toBe('4');
    expect(upload.get('tax_form_classification')).toBe(kind);
    expect(http.post).toHaveBeenCalledWith('/api/kyc/tax-form-signature', { tax_form_signature: 'Ada', tax_form_version: 5, tax_form_classification: kind });
    expect(http.post).toHaveBeenCalledWith('/api/kyc/change-status', { tax_form_version: 5, tax_form_classification: kind });
    client.clear();
});

test.each(['tax-form-signature', 'change-status'])('a %s conflict refreshes the profile without retrying', async (endpoint) => {
    const client = await openThroughUpload();
    if (endpoint === 'tax-form-signature') conflict = endpoint;
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    if (endpoint === 'change-status') {
        fireEvent.click(await screen.findByRole('button', { name: 'Identity done' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Photo done' }));
        conflict = endpoint;
        fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));
    }
    await screen.findByText('Are you a US citizen?');
    expect(http.post.mock.calls.filter(([url]) => url.endsWith(endpoint))).toHaveLength(1);
    expect(mockNavigate).not.toHaveBeenCalled();
    await waitFor(() => expect(mockNotice).toHaveBeenCalledWith(expect.objectContaining({ severity: 'error' })));
    client.clear();
});

test('an upload conflict refreshes the profile without replaying the file', async () => {
    const client = await openToUpload();
    conflict = 'upload-tax-form';
    fireEvent.click(screen.getByRole('button', { name: 'Upload fixture' }));
    await screen.findByText('Are you a US citizen?');
    expect(http.post.mock.calls.filter(([url]) => url.endsWith('upload-tax-form'))).toHaveLength(1);
    expect(mockNavigate).not.toHaveBeenCalled();
    client.clear();
});


test.each(['pending', 'failed'])('a successful upload supersedes a %s document lookup', async (readState) => {
    const client = await openToUpload();
    const post = http.post.getMockImplementation()!;
    const get = http.get.getMockImplementation()!;
    let completeUpload: () => Promise<void>;
    let completePreview: () => void;
    let rejectPreview: () => void;
    http.post.mockImplementation((url, raw) => url.endsWith('upload-tax-form')
        ? new Promise((resolve) => { completeUpload = async () => { resolve(await post(url, raw)); }; })
        : post(url, raw));
    fireEvent.click(screen.getByRole('button', { name: 'Upload fixture' }));
    await waitFor(() => expect(completeUpload).toBeDefined());
    http.get.mockImplementation((url) => url.endsWith('get-tax-form-file')
        ? new Promise((resolve, reject) => {
            completePreview = () => resolve({ data: { file: '/private/old.pdf' } });
            rejectPreview = () => reject(new Error('document lookup unavailable'));
        })
        : get(url));
    void client.invalidateQueries('initialTaxForm');
    await waitFor(() => expect(completePreview).toBeDefined());
    if (readState === 'failed') await act(async () => { rejectPreview(); });
    await act(async () => { await completeUpload(); });
    expect(await screen.findByRole('link', { name: 'Download Finished Form' })).toHaveAttribute('href', '/private/tax.pdf');
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    if (readState === 'pending') await act(async () => { completePreview(); });
    expect(screen.getByRole('link', { name: 'Download Finished Form' })).toHaveAttribute('href', '/private/tax.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByLabelText('Type Your Full Name');
    client.clear();
});

test('a newer profile version clears the old document and cannot advance on a stalled or failed lookup', async () => {
    const client = await openThroughUpload();
    // Another tab replaces the document before this tab revisits its answers.
    profile.tax_form_version += 1;
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    await screen.findByText('Review and Confirm Your W-9 Form');
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Back' })).toHaveLength(1));
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    await screen.findByText('Are you a US citizen?');
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Next' })).toHaveLength(1));
    const get = http.get.getMockImplementation()!;
    let failPreview: () => void;
    http.get.mockImplementation((url) => url.endsWith('get-tax-form-file')
        ? new Promise((_resolve, reject) => { failPreview = () => reject(new Error('document lookup unavailable')); })
        : get(url));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(failPreview).toBeDefined());
    await waitFor(() => expect(screen.queryByText('Are you a US citizen?')).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    await act(async () => { failPreview(); });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled());
    expect(screen.queryByRole('link', { name: 'Download Finished Form' })).not.toBeInTheDocument();
    client.clear();
});


test("leaving and reopening KYC cannot reuse an earlier visit's pending document", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    const mount = () => render(<QueryClientProvider client={client}><HelmetProvider><KYCPage /></HelmetProvider></QueryClientProvider>);
    const get = http.get.getMockImplementation()!;
    let finishOldPreview: () => void;
    let previewReads = 0;
    http.get.mockImplementation((url) => {
        if (!url.endsWith('get-tax-form-file')) return get(url);
        previewReads += 1;
        return previewReads === 1
            ? new Promise((resolve) => { finishOldPreview = () => resolve({ data: { file: '/private/old.pdf' } }); })
            : Promise.resolve({ data: { file: '/private/replacement.pdf' } });
    });
    const firstVisit = mount();
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Next' }));
    await waitFor(() => expect(finishOldPreview).toBeDefined());
    firstVisit.unmount();
    // The shared query client outlives the page, as it does during navigation.
    profile.tax_form_version = 5;
    mount();
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Next' }));
    expect(await screen.findByRole('link', { name: 'Download Finished Form' })).toHaveAttribute('href', '/private/replacement.pdf');
    expect(previewReads).toBe(2);
    await act(async () => { finishOldPreview(); });
    expect(screen.getByRole('link', { name: 'Download Finished Form' })).toHaveAttribute('href', '/private/replacement.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    fireEvent.change(await screen.findByLabelText('Type Your Full Name'), { target: { value: 'Ada' } });
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    await waitFor(() => expect(http.post).toHaveBeenCalledWith('/api/kyc/tax-form-signature', { tax_form_signature: 'Ada', tax_form_version: 5, tax_form_classification: 'W-9' }));
    client.clear();
});
