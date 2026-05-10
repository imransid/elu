/**
 * EluInstnt — Stats / Analytics Screen
 * Charts for sent/opened/replied over time, by country, by business type.
 */

import { useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import { BarChart3 } from 'lucide-react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { getStats, getWeeklyStats } from '../api/client.js';

const COLORS = ['#6d28d9', '#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#06b6d4'];
const EMPTY_WEEK = Array.from({ length: 7 }).map((_, i) => ({
  label: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][i],
  sent: 0, opened: 0, replied: 0, scraped: 0,
}));

export default function Stats() {
  const [stats, setStats] = useState(null);
  const [weekly, setWeekly] = useState(EMPTY_WEEK);

  useEffect(() => {
    (async () => {
      try {
        const [s, w] = await Promise.all([getStats(), getWeeklyStats()]);
        setStats(s);
        if (w?.series?.length) setWeekly(w.series);
      } catch { /* ignore */ }
    })();
  }, []);

  const emailStatusData = [
    { name: 'Draft', value: Math.max(0, (stats?.total_leads || 0) - (stats?.total_emails_sent || 0)) },
    { name: 'Sent', value: stats?.total_emails_sent || 0 },
    { name: 'Replied', value: stats?.total_replies || 0 },
  ];

  const CustomTooltip = ({ active, payload, label }) => {
    if (!active || !payload) return null;
    return (
      <div style={{ background: 'var(--color-surface-200)', border: '1px solid var(--color-surface-300)', borderRadius: 'var(--radius-md)', padding: '8px 12px', fontSize: '12px' }}>
        <div style={{ fontWeight: 600, marginBottom: '4px', color: 'var(--color-text-primary)' }}>{label}</div>
        {payload.map((p, i) => (
          <div key={i} style={{ color: p.color, display: 'flex', gap: '8px' }}>
            <span>{p.name}:</span><span style={{ fontWeight: 600 }}>{p.value}</span>
          </div>
        ))}
      </div>
    );
  };

  return (
    <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} style={{ height: '100%', overflow: 'auto', padding: '24px' }}>
      <h1 style={{ fontSize: '22px', fontWeight: 700, color: 'var(--color-text-primary)', marginBottom: '20px', display: 'flex', alignItems: 'center', gap: '8px' }}>
        <BarChart3 size={22} style={{ color: 'var(--color-brand-500)' }} /> Analytics
      </h1>

      <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr', gap: '16px' }}>
        {/* Weekly Activity Chart */}
        <div className="glass-card">
          <h3 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--color-text-primary)', marginBottom: '16px' }}>Weekly Activity</h3>
          <div style={{ height: '280px' }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={weekly}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--color-surface-300)" />
                <XAxis dataKey="label" stroke="var(--color-text-muted)" fontSize={11} />
                <YAxis stroke="var(--color-text-muted)" fontSize={11} allowDecimals={false} />
                <Tooltip content={<CustomTooltip />} />
                <Bar dataKey="scraped" fill="#6d28d9" radius={[4, 4, 0, 0]} name="Scraped" />
                <Bar dataKey="sent" fill="#3b82f6" radius={[4, 4, 0, 0]} name="Sent" />
                <Bar dataKey="opened" fill="#f59e0b" radius={[4, 4, 0, 0]} name="Opened" />
                <Bar dataKey="replied" fill="#10b981" radius={[4, 4, 0, 0]} name="Replied" />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>

        {/* Email Status Breakdown */}
        <div className="glass-card">
          <h3 style={{ fontSize: '14px', fontWeight: 600, color: 'var(--color-text-primary)', marginBottom: '16px' }}>Email Breakdown</h3>
          <div style={{ height: '280px' }}>
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie data={emailStatusData} dataKey="value" nameKey="name" cx="50%" cy="50%" outerRadius={80} innerRadius={50} strokeWidth={0}>
                  {emailStatusData.map((_, idx) => <Cell key={idx} fill={COLORS[idx % COLORS.length]} />)}
                </Pie>
                <Tooltip content={<CustomTooltip />} />
              </PieChart>
            </ResponsiveContainer>
            <div style={{ display: 'flex', justifyContent: 'center', gap: '16px', marginTop: '-8px' }}>
              {emailStatusData.map((item, idx) => (
                <div key={item.name} style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px', color: 'var(--color-text-secondary)' }}>
                  <div style={{ width: 8, height: 8, borderRadius: '50%', background: COLORS[idx] }} />
                  {item.name}: {item.value}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>

      {/* Summary Stats */}
      <div style={{ display: 'flex', gap: '12px', marginTop: '16px' }}>
        {[
          { label: 'Total Leads', value: stats?.total_leads ?? 0 },
          { label: 'Emails Sent', value: stats?.total_emails_sent ?? 0 },
          { label: 'Reply Rate', value: `${stats?.reply_rate ?? 0}%` },
          { label: 'Active Pipelines', value: stats?.active_pipelines ?? 0 },
        ].map((s) => (
          <div key={s.label} className="glass-card" style={{ flex: 1, textAlign: 'center' }}>
            <div style={{ fontSize: '24px', fontWeight: 700, color: 'var(--color-text-primary)' }}>{s.value}</div>
            <div style={{ fontSize: '11px', color: 'var(--color-text-tertiary)', marginTop: '2px' }}>{s.label}</div>
          </div>
        ))}
      </div>
    </motion.div>
  );
}
