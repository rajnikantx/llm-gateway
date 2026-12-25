-- Atomic Post-Flight TPM & USD Micro-Dollar Reconciliation
-- KEYS[1] = tpm_bucket_key
-- KEYS[2] = daily_usd_key
-- KEYS[3] = monthly_usd_key
-- ARGV[1] = now_ms
-- ARGV[2] = tpm_limit (0 = unlimited)
-- ARGV[3] = est_tokens
-- ARGV[4] = actual_tokens
-- ARGV[5] = est_cost_micros
-- ARGV[6] = actual_cost_micros

local now_ms = tonumber(ARGV[1])
local tpm_limit = tonumber(ARGV[2])
local est_tokens = tonumber(ARGV[3])
local actual_tokens = tonumber(ARGV[4])
local est_cost = tonumber(ARGV[5])
local actual_cost = tonumber(ARGV[6])

-- 1. Reconcile TPM token bucket
if tpm_limit > 0 then
    local token_delta = est_tokens - actual_tokens
    if token_delta ~= 0 then
        local bucket = redis.call("HMGET", KEYS[1], "tokens", "last_refill_ms")
        local tokens = tonumber(bucket[1]) or tpm_limit
        local last_ms = tonumber(bucket[2]) or now_ms
        local elapsed = math.max(0, now_ms - last_ms)
        local refilled = math.min(tpm_limit, tokens + (elapsed * tpm_limit / 60000.0))
        local adjusted = math.max(0, math.min(tpm_limit, refilled + token_delta))
        redis.call("HSET", KEYS[1], "tokens", tostring(adjusted), "last_refill_ms", tostring(now_ms))
        redis.call("PEXPIRE", KEYS[1], 120000)
    end
end

-- 2. Reconcile daily & monthly USD micro-dollar spend (clamped >= 0)
local cost_delta = actual_cost - est_cost
local new_daily = tonumber(redis.call("GET", KEYS[2]) or "0")
local new_monthly = tonumber(redis.call("GET", KEYS[3]) or "0")

if cost_delta ~= 0 then
    new_daily = tonumber(redis.call("INCRBY", KEYS[2], cost_delta))
    if new_daily < 0 then
        redis.call("SET", KEYS[2], "0")
        new_daily = 0
    end
    if tonumber(redis.call("TTL", KEYS[2])) < 0 then
        redis.call("EXPIRE", KEYS[2], 172800)
    end

    new_monthly = tonumber(redis.call("INCRBY", KEYS[3], cost_delta))
    if new_monthly < 0 then
        redis.call("SET", KEYS[3], "0")
        new_monthly = 0
    end
    if tonumber(redis.call("TTL", KEYS[3])) < 0 then
        redis.call("EXPIRE", KEYS[3], 3024000)
    end
end

return {1, new_daily, new_monthly}
