-- Shared Distributed Circuit Breaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED) + EWMA TTFT
-- KEYS[1] = cb_hash_key     (lgw:cb:{provider}:{model})
-- KEYS[2] = ewma_hash_key   (lgw:ewma:ttft:{provider}:{model})
-- ARGV[1] = action          ("allow" | "success" | "failure" | "reset")
-- ARGV[2] = now_ms
-- ARGV[3] = failure_threshold (default 5)
-- ARGV[4] = cooldown_ms       (default 30000)
-- ARGV[5] = observed_ttft_ms  (for "success"; < 0 to skip EWMA update)
-- ARGV[6] = alpha             (default 0.2)

local action = ARGV[1]
local now_ms = tonumber(ARGV[2])
local threshold = tonumber(ARGV[3]) or 5
local cooldown_ms = tonumber(ARGV[4]) or 30000
local ttft_ms = tonumber(ARGV[5]) or -1
local alpha = tonumber(ARGV[6]) or 0.2

local cb = redis.call("HMGET", KEYS[1], "state", "fail_count", "opened_at_ms", "half_open_inflight")
local state = cb[1] or "CLOSED"
local fail_count = tonumber(cb[2]) or 0
local opened_at = tonumber(cb[3]) or 0
local inflight = tonumber(cb[4]) or 0

if action == "allow" then
    if state == "CLOSED" then
        return {1, "CLOSED", fail_count}
    elseif state == "OPEN" then
        if (now_ms - opened_at) >= cooldown_ms then
            redis.call(
                "HSET", KEYS[1],
                "state", "HALF_OPEN",
                "half_open_inflight", "1"
            )
            redis.call("EXPIRE", KEYS[1], 3600)
            return {1, "HALF_OPEN", fail_count}
        end
        return {0, "OPEN", fail_count}
    elseif state == "HALF_OPEN" then
        if inflight == 0 then
            redis.call("HSET", KEYS[1], "half_open_inflight", "1")
            redis.call("EXPIRE", KEYS[1], 3600)
            return {1, "HALF_OPEN", fail_count}
        end
        return {0, "HALF_OPEN", fail_count}
    end
    return {1, state, fail_count}

elseif action == "success" then
    redis.call(
        "HSET", KEYS[1],
        "state", "CLOSED",
        "fail_count", "0",
        "opened_at_ms", "0",
        "half_open_inflight", "0"
    )
    redis.call("EXPIRE", KEYS[1], 3600)

    if ttft_ms >= 0 then
        local ewma_data = redis.call("HMGET", KEYS[2], "ewma_ms", "samples")
        local prev_ewma = tonumber(ewma_data[1])
        local samples = (tonumber(ewma_data[2]) or 0) + 1
        local new_ewma = ttft_ms
        if prev_ewma ~= nil then
            new_ewma = (alpha * ttft_ms) + ((1.0 - alpha) * prev_ewma)
        end
        redis.call(
            "HSET", KEYS[2],
            "ewma_ms", string.format("%.2f", new_ewma),
            "samples", tostring(samples),
            "updated_at_ms", tostring(now_ms)
        )
        redis.call("EXPIRE", KEYS[2], 3600)
    end
    return {1, "CLOSED", 0}

elseif action == "failure" then
    local new_fails = fail_count + 1
    if state == "HALF_OPEN" or new_fails >= threshold then
        redis.call(
            "HSET", KEYS[1],
            "state", "OPEN",
            "fail_count", tostring(new_fails),
            "opened_at_ms", tostring(now_ms),
            "half_open_inflight", "0"
        )
        redis.call("EXPIRE", KEYS[1], 3600)
        return {0, "OPEN", new_fails}
    else
        redis.call(
            "HSET", KEYS[1],
            "state", "CLOSED",
            "fail_count", tostring(new_fails),
            "half_open_inflight", "0"
        )
        redis.call("EXPIRE", KEYS[1], 3600)
        return {1, "CLOSED", new_fails}
    end

elseif action == "reset" then
    redis.call(
        "HSET", KEYS[1],
        "state", "CLOSED",
        "fail_count", "0",
        "opened_at_ms", "0",
        "half_open_inflight", "0"
    )
    redis.call("EXPIRE", KEYS[1], 3600)
    return {1, "CLOSED", 0}
end

return {0, "UNKNOWN_ACTION", fail_count}
