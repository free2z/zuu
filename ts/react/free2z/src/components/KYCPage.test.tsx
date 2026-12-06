import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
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
