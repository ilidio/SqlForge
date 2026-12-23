import { useState } from 'react';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';

interface Props {
    title: string;
    description: string;
    names: string[];
    initial: Record<string, string>;
    confirmLabel: string;
    /** Ask for a name too (saving a query). */
    askName?: boolean;
    onCancel: () => void;
    onConfirm: (values: Record<string, string>, name: string) => void;
}

/** Mounted only while open, so its fields start from `initial` every time. */
export function QueryParameterDialog({ title, description, names, initial, confirmLabel, askName, onCancel, onConfirm }: Props) {
    const [values, setValues] = useState(initial);
    const [name, setName] = useState('');

    return (
        <Dialog open onOpenChange={open => !open && onCancel()}>
            <DialogContent className="max-w-md">
                <DialogHeader>
                    <DialogTitle>{title}</DialogTitle>
                    <DialogDescription>{description}</DialogDescription>
                </DialogHeader>
                <form
                    className="space-y-3"
                    onSubmit={e => {
                        e.preventDefault();
                        onConfirm(Object.fromEntries(names.map(n => [n, values[n] ?? ''])), name.trim());
                    }}
                >
                    {askName && (
                        <div className="grid gap-1">
                            <Label htmlFor="favorite-name">Name</Label>
                            <Input id="favorite-name" autoFocus value={name} onChange={e => setName(e.target.value)} />
                        </div>
                    )}
                    {names.map(n => (
                        <div key={n} className="grid gap-1">
                            <Label htmlFor={`param-${n}`}>:{n}</Label>
                            <Input id={`param-${n}`} value={values[n] ?? ''} onChange={e => setValues({ ...values, [n]: e.target.value })} />
                        </div>
                    ))}
                    <DialogFooter>
                        <Button type="button" variant="ghost" size="sm" onClick={onCancel}>Cancel</Button>
                        <Button type="submit" size="sm" disabled={askName && !name.trim()}>{confirmLabel}</Button>
                    </DialogFooter>
                </form>
            </DialogContent>
        </Dialog>
    );
}
