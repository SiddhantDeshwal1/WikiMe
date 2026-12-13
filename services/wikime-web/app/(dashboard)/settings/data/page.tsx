import type { Metadata } from 'next';
import { DataTransferView } from '@/components/settings/DataTransferView';

export const metadata: Metadata = {
  title: 'Export / Import Data — Settings — WikiMe',
  description:
    'Export your workspace memories and conversations or import documents into your queue.',
};

export default function SettingsDataPage() {
  return <DataTransferView />;
}
