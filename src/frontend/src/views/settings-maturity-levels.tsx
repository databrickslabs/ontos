import SettingsPageWrapper from '@/components/settings/settings-page-wrapper';
import MaturityLevelsSettings from '@/components/settings/maturity-levels-settings';
import AdmSchemaSettings from '@/components/settings/adm-schema-settings';
import AuthoritySettings from '@/components/settings/authority-settings';
import MaturityBulkEvaluationCard from '@/components/settings/maturity-bulk-evaluation-card';
import { useTranslation } from 'react-i18next';

export default function SettingsMaturityLevelsView() {
  const { t } = useTranslation(['settings']);
  return (
    <SettingsPageWrapper title={t('settings:tabs.maturityLevels', 'Maturity Levels')} permissionId="settings-maturity-levels">
      <MaturityLevelsSettings />
      <AdmSchemaSettings />
      <AuthoritySettings />
      <div className="mt-6">
        <MaturityBulkEvaluationCard />
      </div>
    </SettingsPageWrapper>
  );
}
