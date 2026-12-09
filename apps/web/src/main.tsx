import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';

import { redeemDashboardGrant } from '@/api/dashboardGrant';

import App from './App';
import './index.css';

const root = document.getElementById('root');
if (!root) throw new Error('Missing application root');

const initialOperatorToken = await redeemDashboardGrant();
createRoot(root).render(
  <StrictMode>
    <App initialOperatorToken={initialOperatorToken} />
  </StrictMode>,
);
