import axios from "axios";
import { withCache } from "./cache";

const DEFAULT_DEPLOYED_API_URL = "https://f1-aixcel.onrender.com";

const API_URL = import.meta.env.DEV
  ? "http://127.0.0.1:8000"
  : import.meta.env.VITE_API_URL || DEFAULT_DEPLOYED_API_URL;

const NORMALIZED_API_URL = API_URL.replace(/\/+$/, "");

// Optional application-level key if the FastAPI backend checks X-API-Key.
// Never place Gemini or Groq secret keys in VITE_* variables.
const API_KEY = import.meta.env.VITE_API_KEY || "";

const apiClient = axios.create({
  baseURL: NORMALIZED_API_URL,
  timeout: 30000,
  headers: {
    "Content-Type": "application/json",
    ...(API_KEY ? { "X-API-Key": API_KEY } : {}),
  },
});

const MAX_RETRIES = 2;
const RETRY_DELAY_MS = 800;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

apiClient.interceptors.response.use(
  (response) => response,
  async (error) => {
    const config = error.config;
    if (!config) {
      return Promise.reject(error);
    }

    config._retryCount = config._retryCount || 0;

    const isRetryable =
      !error.response ||
      error.code === "ECONNABORTED" ||
      error.code === "ERR_NETWORK" ||
      (error.response.status >= 500 && error.response.status < 600);

    if (isRetryable && config._retryCount < MAX_RETRIES) {
      config._retryCount += 1;
      await sleep(RETRY_DELAY_MS * config._retryCount);
      return apiClient(config);
    }

    return Promise.reject(error);
  }
);

let _wakePromise = null;

export const wakeBackend = () => {
  if (!_wakePromise) {
    _wakePromise = apiClient
      .get("/health", { timeout: 60000 })
      .then((response) => response.data)
      .catch((error) => {
        console.warn("Backend wake-up failed:", error.message);
        _wakePromise = null;
        return null;
      });
  }
  return _wakePromise;
};

export const getSessionResults = async (year, gp, sessionType) => {
  return withCache(`results:${year}:${gp}:${sessionType}`, async () => {
    const response = await apiClient.get(
      `/sessions/${year}/${encodeURIComponent(gp)}/${sessionType}/results`,
      { timeout: 60000 }
    );
    return response.data;
  });
};

export const getEventSchedule = async (year) => {
  return withCache(`schedule:${year}`, async () => {
    const response = await apiClient.get(`/sessions/${year}/events`, {
      timeout: 60000,
    });
    return response.data;
  });
};

export const sendChatMessage = async (message, history) => {
  const response = await apiClient.post(
    "/chat",
    { message, history },
    { timeout: 60000 }
  );
  return response.data;
};

export const getDriverStandings = async (year) => {
  return withCache(`driver-standings:${year}`, async () => {
    const response = await apiClient.get(`/standings/${year}/drivers`, {
      timeout: 60000,
    });
    return response.data;
  });
};

export const getConstructorStandings = async (year) => {
  return withCache(`constructor-standings:${year}`, async () => {
    const response = await apiClient.get(`/standings/${year}/constructors`, {
      timeout: 60000,
    });
    return response.data;
  });
};

export const getTrackMap = async (year, gp, sessionType) => {
  return withCache(`trackmap:${year}:${gp}:${sessionType}`, async () => {
    const response = await apiClient.get(
      `/circuit/${year}/${encodeURIComponent(gp)}/${sessionType}/track-map`,
      { timeout: 60000 }
    );
    return response.data;
  });
};

export const getRaceSummary = async (year, gp, sessionType) => {
  return withCache(`summary:${year}:${gp}:${sessionType}`, async () => {
    const response = await apiClient.get(
      `/summary/${year}/${encodeURIComponent(gp)}/${sessionType}`,
      { timeout: 60000 }
    );
    return response.data;
  });
};

export const getPersonImage = async (name) => {
  return withCache(`person-image:${name}`, async () => {
    const response = await apiClient.get("/media/person-image", {
      params: { name },
    });
    return response.data;
  });
};

export const getPageImage = async (title) => {
  return withCache(`page-image:${title}`, async () => {
    const response = await apiClient.get("/media/page-image", {
      params: { title },
    });
    return response.data;
  });
};

export const getSessionDrivers = async (year, gp, sessionType) => {
  return withCache(`session-drivers:${year}:${gp}:${sessionType}`, async () => {
    const response = await apiClient.get(
      `/telemetry/${year}/${encodeURIComponent(gp)}/${sessionType}/drivers`,
      { timeout: 60000 }
    );
    return response.data;
  });
};

export const getTelemetryComparison = async (
  year,
  gp,
  sessionType,
  driver1,
  driver2
) => {
  return withCache(
    `telemetry:${year}:${gp}:${sessionType}:${driver1}:${driver2}`,
    async () => {
      const response = await apiClient.get(
        `/telemetry/${year}/${encodeURIComponent(gp)}/${sessionType}/compare`,
        {
          params: { driver1, driver2 },
          timeout: 60000,
        }
      );
      return response.data;
    }
  );
};

export const getCoachingFeedback = async (
  year,
  gp,
  sessionType,
  driver,
  referenceDriver
) => {
  return withCache(
    `coach:${year}:${gp}:${sessionType}:${driver}:${referenceDriver}`,
    async () => {
      const response = await apiClient.get(
        `/coach/${year}/${encodeURIComponent(gp)}/${sessionType}`,
        {
          params: { driver, reference_driver: referenceDriver },
          timeout: 60000,
        }
      );
      return response.data;
    }
  );
};

export const getPersonBio = async (name) => {
  return withCache(`person-bio:${name}`, async () => {
    const response = await apiClient.get("/media/person-bio", {
      params: { name },
    });
    return response.data;
  });
};

export default apiClient;
