import { compDefine } from '@wwf971/react-doc';
import { PasswordGenerate } from './PasswordGenerate.jsx';

export const PasswordGenerateDefine = compDefine(PasswordGenerate, {
	expose: { meta: { label: 'Password generator', description: 'Strong random passwords, made in the page by Web Crypto; nothing is kept or sent.' } },
});
