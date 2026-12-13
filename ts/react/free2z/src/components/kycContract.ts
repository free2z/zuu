import axios from 'axios';
import type { KYCAction, KYCState } from './KYCPage';

export function taxFormPrecondition(state: KYCState) {
    if (state.is_us === null || state.is_individual === null ||
        state.tax_form_version === null || !Number.isSafeInteger(state.tax_form_version)) {
        throw new Error('Reload your tax form before continuing.');
    }
    return {
        tax_form_version: state.tax_form_version,
        tax_form_classification: state.is_us ? 'W-9' : state.is_individual ? 'W-8BEN' : 'W-8BEN-E',
    };
}

export async function refreshAfterTaxConflict(error: any, dispatch: React.Dispatch<KYCAction>) {
    if (error?.response?.status !== 409) return;
    try {
        const { data } = await axios.get('/api/kyc/user-profile');
        // A new document needs another review. Never retry the rejected write.
        dispatch({ type: 'REFRESH_TAX_PROFILE', payload: data });
    } catch {
        // The caller keeps the failure visible if the refresh is unavailable.
    }
}
