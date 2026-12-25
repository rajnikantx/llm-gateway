-- Atomic Pre-Flight RPM (Sliding Window) + TPM (Token Bucket) + Daily/Monthly USD Cap
-- KEYS[1] = rpm_zset_key
-- KEYS[2] = tpm_bucket_key
-- KEYS[3] = daily_usd_key
-- KEYS[4] = monthly_usd_key
-- ARGV[1] = now_ms
-- ARGV[2] = request_id
-- ARGV[3] = rpm_limit (0 = unlimited)
-- ARGV[4] = tpm_limit (0 = unlimited)
-- ARGV[5] = est_tokens
-- ARGV[6] = daily_cap_micros (0 = unlimited)
-- ARGV[7] = monthly_cap_micros (0 = unlimited)
-- ARGV[8] = est_cost_micros

local now_ms = tonumber(ARGV[1])
local request_id = ARGV[2]
local rpm_limit = tonumber(ARGV[3])
local tpm_limit = tonumber(ARGV[4])
local est_tokens = tonumber(ARGV[5])
local daily_cap = tonumber(ARGV[6])
local monthly_cap = tonumber(ARGV[7])
local est_cost = tonumber(ARGV[8])

-- 1. Sliding-Window RPM check (60,000 ms window)
local current_rpm = 0
if rpm_limit > 0 then
    redis.call("ZREMRANGEBYSCORE", KEYS[1], 0, now_ms - 60000)
    current_rpm = tonumber(redis.call("ZCARD", KEYS[1]))
    if current_rpm >= rpm_limit then
        local oldest = redis.call("ZRANGE", KEYS[1], 0, 0, "WITHSCORES")
        local retry_ms = 1000
        if oldest[2] then
            retry_ms = math.floor(tonumber(oldest[2]) + 60000 - now_ms)
        end
        return {0, "RPM_EXCEEDED", current_rpm, 0, math.max(retry_ms, 100), 0, 0}
    end
end

-- 2. Token-Bucket TPM check (continuous refill rate = tpm_limit / 60000 tokens per ms)
local refilled = tpm_limit
if tpm_limit > 0 then
    local bucket = redis.call("HMGET", KEYS[2], "tokens", "last_refill_ms")
    local tokens = tonumber(bucket[1]) or tpm_limit
    local last_ms = tonumber(bucket[2]) or now_ms
    local elapsed = math.max(0, now_ms - last_ms)
    refilled = math.min(tpm_limit, tokens + (elapsed * tpm_limit / 60000.0))
    if refilled < est_tokens then
        local deficit = est_tokens - refilled
        local retry_ms = math.ceil(deficit * 60000.0 / tpm_limit)
        return {0, "TPM_EXCEEDED", current_rpm, math.floor(refilled), math.max(retry_ms, 100), 0, 0}
    end
end

-- 3. Daily & Monthly USD Spend Cap check (integer micro-dollars)
local daily_spent = tonumber(redis.call("GET", KEYS[3]) or "0")
local monthly_spent = tonumber(redis.call("GET", KEYS[4]) or "0")

if daily_cap > 0 and (daily_spent + est_cost) > daily_cap then
    return {0, "DAILY_BUDGET_EXCEEDED", current_rpm, math.floor(refilled), 0, 0, 0}
end
if monthly_cap > 0 and (monthly_spent + est_cost) > monthly_cap then
    return {0, "MONTHLY_BUDGET_EXCEEDED", current_rpm, math.floor(refilled), 0, 0, 0}
end

-- 4. All checks passed -> commit all reservations atomically
local new_rpm = current_rpm
if rpm_limit > 0 then
    redis.call("ZADD", KEYS[1], now_ms, request_id)
    redis.call("PEXPIRE", KEYS[1], 65000)
    new_rpm = current_rpm + 1
end

local new_tokens = refilled
if tpm_limit > 0 then
    new_tokens = math.max(0, refilled - est_tokens)
    redis.call("HSET", KEYS[2], "tokens", tostring(new_tokens), "last_refill_ms", tostring(now_ms))
    redis.call("PEXPIRE", KEYS[2], 120000)
end

local new_daily = daily_spent
local new_monthly = monthly_spent
if est_cost > 0 then
    new_daily = tonumber(redis.call("INCRBY", KEYS[3], est_cost))
    if tonumber(redis.call("TTL", KEYS[3])) < 0 then
        redis.call("EXPIRE", KEYS[3], 172800)
    end
    new_monthly = tonumber(redis.call("INCRBY", KEYS[4], est_cost))
    if tonumber(redis.call("TTL", KEYS[4])) < 0 then
        redis.call("EXPIRE", KEYS[4], 3024000)
    end
end

-- Compute 80% soft-alert flags
local daily_soft = 0
if daily_cap > 0 and (new_daily * 100 >= daily_cap * 80) then
    daily_soft = 1
end
local monthly_soft = 0
if monthly_cap > 0 and (new_monthly * 100 >= monthly_cap * 80) then
    monthly_soft = 1
end

return {1, "OK", new_rpm, math.floor(new_tokens), 0, daily_soft, monthly_soft}
