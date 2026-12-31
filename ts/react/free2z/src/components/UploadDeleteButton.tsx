import axios from 'axios';
import { useState } from 'react';
import { Button } from '@mui/material';
import Delete from '@mui/icons-material/Delete';

type UploadDeleteButtonProps = {
    finish: () => void,
    uploadId: number,
};

const UploadDeleteButton = (props: UploadDeleteButtonProps) => {
    const { finish, uploadId } = props; // Add uploadItemId if using ID from props
    const [isConfirmingDelete, setIsConfirmingDelete] = useState(false);
    const [buttonText, setButtonText] = useState('DELETE');

    const handleClick = () => {
        if (isConfirmingDelete) {
            deleteItem();
        } else {
            setIsConfirmingDelete(true);
            setButtonText('REALLY?');
        }
    };

    const deleteItem = async () => {
        try {
            await axios.delete(
                `/api/myuploads/${uploadId}`
            );
            finish();
        } catch {
            console.error('Error deleting item');
            finish();
        }
    };

    return (
        <Button
            fullWidth
            color="warning"
            onClick={handleClick}
        >
            <Delete />
            {buttonText}
        </Button>
    );
};

export default UploadDeleteButton;
