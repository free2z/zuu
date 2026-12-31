import { LoginTwoTone } from "@mui/icons-material";
import {
    Stack, Tooltip, TextField, InputAdornment, Button,
    Typography, IconButton, useTheme, Link,
} from "@mui/material";
import { SUCCESS_MESSAGES, getRando } from "./RandomSuccess";
import TuziIcon from "./TuziIcon";
import { useGlobalState } from "../state/global";
import TuzisButton from "./TuzisButton";
import { useState } from "react";
import axios from "axios";
import { donationKey, resolveDonation } from "../donationIdempotency";
import { SimpleCreator } from "./MySubscribers";
import { TabPanel } from "./TabPanel";


type Donate2ZPanelProps = {
    value: number,
    creator: SimpleCreator,
    handleChangeIndex: (index: number) => void,
}

export default function Donate2ZPanel(props: Donate2ZPanelProps) {
    const { value, creator, handleChangeIndex } = props;
    const [current, setCurrent] = useGlobalState("creator")
    const [snackbar, setSnackbar] = useGlobalState("snackbar")
    const [loginModal, setLoginModal] = useGlobalState("loginModal")
    const [num2z, setNum2z] = useState(10 as number | null)
    const [error, setError] = useState(false)
    const [sending, setSending] = useState(false)
    const theme = useTheme()

    const handleInputChange = (event: React.ChangeEvent<HTMLInputElement>) => {
        const tuzisInput = event.target.value;

        if (tuzisInput === "") {
            setError(true);
            setNum2z(null);  // Set num2z to null when the field is empty
            return;
        }

        const tuzis = Number(tuzisInput);
        if (!Number.isInteger(tuzis) || tuzis < 1 || tuzis > Number(current.tuzis)) {
            setError(true);
        } else {
            setError(false);
            setNum2z(tuzis);
        }
    }
    const handleDonate = (anon: boolean) => {
        if (sending || num2z === null) return
        const donation = {
            payer: current.username,
            recipient: creator.username,
            amount: num2z,
            anon,
        }
        const key = donationKey(donation)
        setSending(true)
        axios.post(
            `/api/tuzis/donate-idempotent/${creator.username}`, {
            amount: num2z,
            anon: anon,
        }, {
            headers: { "Idempotency-Key": key },
        }).then((res) => {
            // console.log("DONATE SUCCESS", res)
            resolveDonation(donation, key)
            const replayed = res.data.replayed === true
            setSnackbar({
                ...snackbar,
                severity: replayed ? "info" : "success",
                message: replayed
                    ? "This was already sent. You were not charged again."
                    : getRando(SUCCESS_MESSAGES),
                open: true,
                duration: undefined,
            })
            if (!replayed) {
                setCurrent({
                    ...current,
                    tuzis: res.data.balance,
                })
                return
            }
            // A replayed receipt holds the balance of the original donation.
            return axios.get("/api/auth/user/").then((fresh) => {
                if (fresh.data?.username === donation.payer) {
                    setCurrent(fresh.data)
                }
            }, () => {})
        }).catch((res) => {
            // console.log("DONATE ERROR", res)
            // The key is kept: the answer may be lost for a donation that
            // happened, and a refusal leaves the key free to use again. Only
            // a key the server ties to another donation is of no more use.
            if (res?.response?.data?.code === "idempotency_mismatch") {
                resolveDonation(donation, key)
            }
            setSnackbar({
                ...snackbar,
                severity: "warning",
                message: "Backend Error :(",
                open: true,
                duration: undefined,
            })
        }).finally(() => setSending(false))
    }


    return (
        <TabPanel value={value} index={0}>
            <Stack
                direction="column" spacing={3}
                alignItems="center"
            >
                <Typography variant="body2">Share usage credits. This does not create USD earnings.</Typography>
                {current.username &&
                    <TuzisButton {...current} />
                }
                {current.username && Number(current.tuzis) > 1 &&
                    <Stack direction="column" spacing={2}>

                        <TextField
                            value={num2z !== null ? num2z : ''}
                            style={{
                                maxWidth: "200px",
                            }}
                            size="small"
                            helperText={error ? "Invalid amount" : "Number of usage credits to share"}
                            // fullWidth
                            error={error}
                            onChange={handleInputChange}
                            type="text"
                            InputProps={{
                                endAdornment: (
                                    <InputAdornment position="start">
                                        <TuziIcon />
                                    </InputAdornment>
                                ),
                            }}
                        />

                        <Button
                            size="small"
                            color="success"
                            variant="outlined"
                            onClick={() => {
                                handleDonate(false);
                            }}
                            disabled={error || sending}
                        >
                            Share 2Zs
                        </Button>
                        <Button
                            size="small"
                            color="secondary"
                            variant="outlined"
                            onClick={() => {
                                handleDonate(true);
                            }}
                            disabled={error || sending}
                        >
                            Share with username hidden
                        </Button>
                    </Stack>
                }
                {!current.username &&
                    <>

                        <Typography>
                            Log in to share 2Zs.
                        </Typography>
                        <Tooltip title="Log in to share 2Zs">
                            <IconButton
                                onClick={() => {
                                    setLoginModal(true)
                                }}
                            >
                                <LoginTwoTone />
                            </IconButton>
                        </Tooltip>
                        <Typography>
                            Or, you can <Link
                                component={"span"}
                                onClick={(e) => {
                                    e.preventDefault()
                                    handleChangeIndex(0)
                                }}
                                style={{
                                    cursor: "pointer",
                                }}
                            >use Zcash</Link>
                        </Typography>
                    </>
                }
            </Stack>
        </TabPanel>
    )
}
