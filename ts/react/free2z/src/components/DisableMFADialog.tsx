import React, { useRef, useState } from 'react';
import axios, { AxiosResponse } from 'axios';
import { useMutation, useQueryClient } from 'react-query';
import {
    Alert, Button, Dialog, DialogActions, DialogContent, DialogContentText,
    DialogTitle, Link, Stack, TextField,
} from '@mui/material';

type Proof = 'code' | 'password';

const FIELDS = {
    code: {
        label: 'Verification Code',
        type: 'text',
        autoComplete: 'one-time-code',
        prompt: 'Enter the current 6-digit code from your authenticator app to disable Multi-Factor Auth.',
        other: 'Use your password instead',
    },
    password: {
        label: 'Current Password',
        type: 'password',
        autoComplete: 'current-password',
        prompt: 'Enter your password to disable Multi-Factor Auth.',
        other: 'Use an authenticator code instead',
    },
} as const;

/** What a refused request tells the reader. `response` is undefined when there was none. */
function refusalMessage(response: any): string {
    if (response?.status === 429) {
        const seconds = Math.ceil(Number(response.headers?.['retry-after']));
        if (!(seconds > 0)) return 'Too many attempts. Wait a few minutes and try again.';
        const count = seconds >= 60 ? Math.ceil(seconds / 60) : seconds;
        const unit = seconds >= 60 ? 'minute' : 'second';
        return `Too many attempts. Wait ${count} ${unit}${count === 1 ? '' : 's'} and try again.`;
    }
    return response?.data?.message || response?.data?.detail || 'Error disabling MFA';
}

interface DisableMFADialogProps {
    open: boolean;
    onClose: () => void;
    onDisabled: (response: AxiosResponse) => void;
    /** Whether the account has a password to offer in place of a code. */
    hasPassword: boolean;
    fullScreen?: boolean;
}

const DisableMFADialog: React.FC<DisableMFADialogProps> = ({
    open, onClose, onDisabled, hasPassword, fullScreen,
}) => {
    const [proof, setProof] = useState<Proof>('code');
    const [value, setValue] = useState('');
    const input = useRef<HTMLInputElement>(null);
    const queryClient = useQueryClient();
    const field = FIELDS[proof];
    const complete = proof === 'code' ? /^\d{6}$/.test(value) : value.length > 0;

    const { mutate, reset, isLoading, error } = useMutation<AxiosResponse, Error>(async () => {
        try {
            return await axios.delete('/api/otp/disable/', {
                data: proof === 'code' ? { token: value } : { password: value },
                timeout: 30000,
            });
        } catch (failure: any) {
            // Throw only the sentence to show.
            throw new Error(refusalMessage(failure?.response ?? failure));
        }
    }, {
        onSuccess: (response) => {
            queryClient.setQueryData('mfaStatus', { enabled: false });
            close();
            onDisabled(response);
        },
        onError: () => {
            setValue('');
            input.current?.focus();
        },
        onSettled: () => {
            queryClient.invalidateQueries('mfaStatus');
        },
    });

    const start = (next: Proof) => {
        setProof(next);
        setValue('');
        reset();
    };

    const close = () => {
        start('code');
        onClose();
    };

    const handleSubmit = (event: React.FormEvent) => {
        event.preventDefault();
        if (complete && !isLoading) mutate();
    };

    return (
        <Dialog
            open={open} onClose={isLoading ? undefined : close} maxWidth="xs" fullWidth
            fullScreen={fullScreen} aria-labelledby="disable-mfa-title"
        >
            <form onSubmit={handleSubmit}>
                <DialogTitle id="disable-mfa-title">Disable MFA</DialogTitle>
                <DialogContent>
                    <Stack direction="column" spacing={2} alignItems="flex-start">
                        <DialogContentText>{field.prompt}</DialogContentText>
                        <TextField
                            // A new field per proof, so that each takes focus.
                            key={proof}
                            id={`disable-mfa-${proof}`}
                            label={field.label}
                            type={field.type}
                            autoComplete={field.autoComplete}
                            inputProps={{
                                inputMode: proof === 'code' ? 'numeric' : undefined,
                                'aria-describedby': error ? 'disable-mfa-error' : undefined,
                            }}
                            inputRef={input}
                            value={value}
                            onChange={(e) => setValue(
                                proof === 'code' ? e.target.value.replace(/\D/g, '') : e.target.value
                            )}
                            error={!!error}
                            autoFocus
                            fullWidth
                            margin="normal"
                        />
                        {error && <Alert id="disable-mfa-error" severity="error">{error.message}</Alert>}
                        {(hasPassword || proof === 'password') && (
                            <Link
                                component="button" type="button" disabled={isLoading}
                                onClick={() => start(proof === 'code' ? 'password' : 'code')}
                            >
                                {field.other}
                            </Link>
                        )}
                    </Stack>
                </DialogContent>
                <DialogActions>
                    <Button onClick={close} disabled={isLoading}>Cancel</Button>
                    <Button type="submit" color="warning" disabled={!complete || isLoading}>
                        Disable MFA
                    </Button>
                </DialogActions>
            </form>
        </Dialog>
    );
};

export default DisableMFADialog;
