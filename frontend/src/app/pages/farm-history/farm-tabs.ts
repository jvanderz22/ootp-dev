import { TabItem } from '../tabs';

/** League → Farm Systems: the ranking now, and over time. */
export function farmTabs(leagueId: string): TabItem[] {
  const base = ['/league', leagueId, 'league', 'systems'];
  return [
    { label: 'Current', link: base, exact: true },
    { label: 'History', link: [...base, 'history'] },
  ];
}
