import { render, fireEvent, screen, cleanup } from '@testing-library/react';
import { createRef } from 'react';
import { describe, it, expect, afterEach } from 'vitest';
import { ScrollArea } from '@/components/ui/scroll-area';
import HelpDialog from '@/components/HelpDialog';

afterEach(cleanup);

describe('keyboard support', () => {
    // F10 focuses the result grid through this ref.
    it('ScrollArea forwards its ref', () => {
        const ref = createRef<HTMLDivElement>();
        render(<ScrollArea ref={ref}>rows</ScrollArea>);
        expect(ref.current).toBeInstanceOf(HTMLElement);
    });

    // ⌘Q quits the app on macOS, so it must not be advertised.
    it('help advertises ⌘T for a new query tab', () => {
        render(<HelpDialog open onOpenChange={() => {}} />);
        fireEvent.click(document.body);
        expect(screen.getByText('⌘ + T')).toBeTruthy();
        expect(screen.queryByText('⌘ + Q')).toBeNull();
    });
});
