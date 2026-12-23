import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { VisualExplain } from '../components/VisualExplain';

describe('VisualExplain', () => {
  it('shows the raw plan for engines without a graph parser', () => {
    render(<VisualExplain plan={[{ detail: 'SCAN users' }]} dialect="sqlite" />);

    expect(screen.getByText(/No graphical plan for sqlite/)).toBeInTheDocument();
    expect(screen.getByText(/SCAN users/)).toBeInTheDocument();
  });
});
