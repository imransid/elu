/**
 * EluInstnt — Splash Screen
 * ===========================
 * Shown while the Python FastAPI backend boots up.
 * Displays the EluInstnt logo with a pulsing animation,
 * status text, and a smooth transition to the main app.
 */

import { motion } from 'framer-motion';
import { Zap, Loader2 } from 'lucide-react';

export default function Splash({ ready }) {
  return (
    <div style={{
      width: '100vw',
      height: '100vh',
      display: 'flex',
      flexDirection: 'column',
      alignItems: 'center',
      justifyContent: 'center',
      background: 'var(--color-surface-0)',
      position: 'relative',
      overflow: 'hidden',
    }}>
      {/* Background gradient glow */}
      <div style={{
        position: 'absolute',
        width: '500px',
        height: '500px',
        borderRadius: '50%',
        background: 'radial-gradient(circle, rgba(109, 40, 217, 0.15) 0%, transparent 70%)',
        filter: 'blur(60px)',
        top: '50%',
        left: '50%',
        transform: 'translate(-50%, -50%)',
      }} />

      {/* Logo */}
      <motion.div
        initial={{ scale: 0.8, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        transition={{ duration: 0.6, ease: [0.16, 1, 0.3, 1] }}
        style={{
          width: 72,
          height: 72,
          borderRadius: '20px',
          background: 'linear-gradient(135deg, var(--color-brand-500), var(--color-brand-800))',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          boxShadow: '0 0 40px rgba(109, 40, 217, 0.3)',
          marginBottom: '24px',
        }}
      >
        <Zap size={36} color="white" strokeWidth={2.5} />
      </motion.div>

      {/* Title */}
      <motion.h1
        initial={{ y: 10, opacity: 0 }}
        animate={{ y: 0, opacity: 1 }}
        transition={{ delay: 0.2, duration: 0.5 }}
        style={{
          fontSize: '28px',
          fontWeight: 800,
          color: 'var(--color-text-primary)',
          letterSpacing: '-0.5px',
          marginBottom: '4px',
        }}
      >
        EluInstnt
      </motion.h1>

      {/* Subtitle */}
      <motion.p
        initial={{ y: 10, opacity: 0 }}
        animate={{ y: 0, opacity: 1 }}
        transition={{ delay: 0.3, duration: 0.5 }}
        style={{
          fontSize: '13px',
          color: 'var(--color-text-tertiary)',
          marginBottom: '40px',
        }}
      >
        AI-Powered Lead Generation
      </motion.p>

      {/* Status */}
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ delay: 0.5 }}
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: '8px',
          color: ready ? 'var(--color-accent-green)' : 'var(--color-text-muted)',
          fontSize: '12px',
        }}
      >
        {ready ? (
          <>
            <motion.div
              initial={{ scale: 0 }}
              animate={{ scale: 1 }}
              transition={{ type: 'spring', stiffness: 500 }}
              style={{
                width: 8,
                height: 8,
                borderRadius: '50%',
                background: 'var(--color-accent-green)',
              }}
            />
            Ready
          </>
        ) : (
          <>
            <motion.div
              animate={{ rotate: 360 }}
              transition={{ repeat: Infinity, duration: 1, ease: 'linear' }}
            >
              <Loader2 size={14} />
            </motion.div>
            Starting backend...
          </>
        )}
      </motion.div>
    </div>
  );
}
