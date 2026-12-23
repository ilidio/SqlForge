import { useRef } from 'react';
import { toast } from 'sonner';
import { Download, Upload } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { api } from '../api';
import { errorMessage } from '@/lib/errors';

export function ConnectionSharing({ onImported }: { onImported?: () => void }) {
    const fileRef = useRef<HTMLInputElement>(null);

    const exportConnections = async () => {
        try {
            const payload = await api.exportConnections();
            const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }));
            const link = document.createElement('a');
            link.href = url;
            link.download = 'sqlforge-connections.json';
            link.click();
            URL.revokeObjectURL(url);
        } catch (e) {
            toast.error(`Export failed: ${errorMessage(e)}`);
        }
    };

    const importConnections = async (file: File) => {
        try {
            const { imported } = await api.importConnections(JSON.parse(await file.text()));
            toast.success(`${imported} connection(s) imported. Set their passwords before connecting.`);
            onImported?.();
        } catch (e) {
            toast.error(`Import failed: ${errorMessage(e)}`);
        }
    };

    return (
        <div className="space-y-3">
            <h3 className="text-sm font-semibold">Share connections</h3>
            <p className="text-xs text-muted-foreground">
                Passwords are stored encrypted on this machine and are never included in the exported file.
            </p>
            <div className="flex gap-2">
                <Button variant="outline" size="sm" className="gap-2" onClick={exportConnections}>
                    <Download size={14} /> Export connections
                </Button>
                <Button variant="outline" size="sm" className="gap-2" onClick={() => fileRef.current?.click()}>
                    <Upload size={14} /> Import connections
                </Button>
                <input
                    ref={fileRef}
                    type="file"
                    accept="application/json,.json"
                    className="hidden"
                    data-testid="import-connections-file"
                    onChange={e => {
                        const file = e.target.files?.[0];
                        e.target.value = '';
                        if (file) importConnections(file);
                    }}
                />
            </div>
        </div>
    );
}
