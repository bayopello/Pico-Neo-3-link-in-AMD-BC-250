// driver_picodp: driver OpenVR (SteamVR, Linux) para el PICO Neo 3 Link en modo DisplayPort.
//
// - Pantalla: el panel DP 1920x3664 (portrait, ojos apilados) en direct mode.
//   ComputeDistortion() reproduce el modelo de driver_pico.dll (PICO Link 1.2.9.1, 0x180022600):
//   rotacion del panel, polinomio de lente en r^2 de grado 10, aberracion cromatica y offsets por IPD
//   que el visor manda en el paquete de ESTADO (tipo 3).
// - Tracking y mandos: HID 2d40:0016 por /dev/hidrawN (protocolo en ../PROTOCOL.md).
//   Arranque: [AA 64 64 72 72 48] -> [AA 00 00] -> reunir chaperone -> [AA 00 01] -> poses.
// - Mandos: se presentan como "oculus_touch" (misma disposicion), con el perfil de entrada
//   de SteamVR {oculus}/input/touch_profile.json, para que los juegos traigan sus bindings.
//
// Ajustes: seccion "driver_picodp" (resources/settings/default.vrsettings; se pueden
// sobrescribir en ~/.local/share/Steam/config/steamvr.vrsettings).

#include <openvr_driver.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <functional>
#include <mutex>
#include <string>
#include <pthread.h>

#include <dirent.h>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>

using namespace vr;

namespace {

const char *kSection = "driver_picodp";

void Log(const char *fmt, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (VRDriverLog()) VRDriverLog()->Log(buf);
}

double Now() {
    using namespace std::chrono;
    return duration<double>(steady_clock::now().time_since_epoch()).count();
}

float GetF(const char *key, float def) {
    EVRSettingsError e = VRSettingsError_None;
    float v = VRSettings()->GetFloat(kSection, key, &e);
    return e == VRSettingsError_None ? v : def;
}
int32_t GetI(const char *key, int32_t def) {
    EVRSettingsError e = VRSettingsError_None;
    int32_t v = VRSettings()->GetInt32(kSection, key, &e);
    return e == VRSettingsError_None ? v : def;
}
bool GetB(const char *key, bool def) {
    EVRSettingsError e = VRSettingsError_None;
    bool v = VRSettings()->GetBool(kSection, key, &e);
    return e == VRSettingsError_None ? v : def;
}

HmdQuaternion_t QuatFromYawPitchRollDeg(float pitch, float yaw, float roll) {
    const float d = 3.14159265f / 180.f;
    float cp = cosf(pitch * d / 2), sp = sinf(pitch * d / 2);
    float cy = cosf(yaw * d / 2), sy = sinf(yaw * d / 2);
    float cr = cosf(roll * d / 2), sr = sinf(roll * d / 2);
    // orden Y (yaw) * X (pitch) * Z (roll)
    HmdQuaternion_t q;
    q.w = cy * cp * cr + sy * sp * sr;
    q.x = cy * sp * cr + sy * cp * sr;
    q.y = sy * cp * cr - cy * sp * sr;
    q.z = cy * cp * sr - sy * sp * cr;
    return q;
}

// ------------------------------------------------------------------ protocolo HID
constexpr int kReportLen = 64;

struct PicoPose {
    double q[4] = {0, 0, 0, 1};  // x y z w
    double pos[3] = {0, 0, 0};
    double vel[3] = {0, 0, 0};
    double angvel[3] = {0, 0, 0};
    uint8_t e[6] = {0, 0, 0x80, 0x80, 0, 0};  // botones (mandos)
    uint8_t sub = 0;
    double t = 0;  // Now() de recepcion
};

int16_t BE16(const uint8_t *p) { return (int16_t)((p[0] << 8) | p[1]); }
float LEF(const uint8_t *p) {
    float f;
    memcpy(&f, p, 4);
    return f;
}

bool DecodePose(const uint8_t *P, PicoPose &out) {
    // P = report[1..63]
    for (int k = 0; k < 4; k++) out.q[k] = LEF(P + 2 + 4 * k);
    for (int k = 0; k < 3; k++) out.pos[k] = LEF(P + 18 + 4 * k);
    for (int k = 0; k < 3; k++) out.vel[k] = BE16(P + 30 + 2 * k) / 1000.0;
    for (int k = 0; k < 3; k++) out.angvel[k] = BE16(P + 42 + 2 * k) / 100.0;
    memcpy(out.e, P + 48, 6);
    out.sub = P[1] & 0x1F;
    double n = sqrt(out.q[0] * out.q[0] + out.q[1] * out.q[1] + out.q[2] * out.q[2] + out.q[3] * out.q[3]);
    if (!(n > 0.9 && n < 1.1)) return false;
    for (double &c : out.q) c /= n;
    return true;
}

std::string FindHidraw() {
    DIR *d = opendir("/sys/class/hidraw");
    if (!d) return "";
    std::string found;
    while (dirent *de = readdir(d)) {
        if (strncmp(de->d_name, "hidraw", 6) != 0) continue;
        std::string ue = std::string("/sys/class/hidraw/") + de->d_name + "/device/uevent";
        FILE *f = fopen(ue.c_str(), "r");
        if (!f) continue;
        char line[256];
        bool match = false;
        while (fgets(line, sizeof(line), f))
            if (strncasecmp(line, "HID_ID=0003:00002D40:00000016", 29) == 0) match = true;
        fclose(f);
        if (match) {
            found = std::string("/dev/") + de->d_name;
            break;
        }
    }
    closedir(d);
    return found;
}

class PicoHid {
public:
    enum Dev { HMD = 0, LEFT = 1, RIGHT = 2 };

    void Start() {
        running_ = true;
        started_ = pthread_create(&thread_, nullptr, [](void *self) -> void * {
            static_cast<PicoHid *>(self)->Loop();
            return nullptr;
        }, this) == 0;
    }
    void Stop() {
        running_ = false;
        if (started_) pthread_join(thread_, nullptr);
        started_ = false;
        CloseFd();
    }
    bool Get(int dev, PicoPose &out) {
        std::lock_guard<std::mutex> lk(mu_);
        out = pose_[dev];
        return out.t > 0;
    }
    void Vibrate(int hand, float seconds, float freq, float amp) {
        uint8_t b[kReportLen] = {0};
        b[0] = 0xAA;
        b[1] = 0x01;
        float v[3] = {seconds < 0.1f ? 0.1f : seconds, freq > 1.f ? 1.f : (freq < 0 ? 0 : freq),
                      amp > 1.f ? 1.f : (amp < 0 ? 0 : amp)};
        memcpy(b + 1 + 4, v, 12);
        b[1 + 16] = hand == RIGHT ? 1 : 0;
        Write(b);
    }
    double LastAny() const { return last_any_.load(); }
    // 12 offsets opticos del ESTADO (P[4..51]); false si aun no han llegado
    bool Offsets(float out[12]) {
        std::lock_guard<std::mutex> lk(mu_);
        if (!have_offsets_) return false;
        memcpy(out, offsets_, sizeof(offsets_));
        return true;
    }

    // callback del hilo HID (se llama con cada pose nueva)
    std::function<void(int, const PicoPose &)> on_pose;

private:
    void CloseFd() {
        std::lock_guard<std::mutex> lk(wmu_);
        if (fd_ >= 0) close(fd_);
        fd_ = -1;
    }
    bool Write(const uint8_t *b) {
        std::lock_guard<std::mutex> lk(wmu_);
        if (fd_ < 0) return false;
        return write(fd_, b, kReportLen) == kReportLen;
    }
    void Cmd(std::initializer_list<uint8_t> body) {
        uint8_t b[kReportLen] = {0};
        b[0] = 0xAA;
        int i = 1;
        for (uint8_t c : body) b[i++] = c;
        Write(b);
    }

    void Loop() {
        int rate = GetI("refresh_rate", 72) == 90 ? 0x5A : 0x48;
        while (running_) {
            std::string path = FindHidraw();
            int fd = path.empty() ? -1 : open(path.c_str(), O_RDWR | O_CLOEXEC);
            if (fd < 0) {
                usleep(1000000);
                continue;
            }
            {
                std::lock_guard<std::mutex> lk(wmu_);
                fd_ = fd;
            }
            Log("picodp: HID abierto %s", path.c_str());

            bool chap_seen[256] = {false};
            int chap_total = -1;
            double opened = Now(), last_pose = 0, hs_started = 0;
            bool hs_active = false;
            long n_pose = 0;
            double last_stat = Now();

            while (running_) {
                pollfd pfd{fd, POLLIN, 0};
                int r = poll(&pfd, 1, 100);
                double now = Now();
                if (r < 0 || (pfd.revents & (POLLERR | POLLHUP | POLLNVAL))) break;
                if (r > 0) {
                    uint8_t buf[256];
                    ssize_t n = read(fd, buf, sizeof(buf));
                    if (n < 0) break;
                    if (n >= kReportLen && buf[0] == 0xAA) {
                        const uint8_t *P = buf + 1;
                        int type = P[1] >> 5;
                        last_any_ = now;
                        if (type <= 2) {
                            PicoPose p;
                            if (DecodePose(P, p)) {
                                p.t = now;
                                {
                                    std::lock_guard<std::mutex> lk(mu_);
                                    pose_[type] = p;
                                }
                                if (on_pose) on_pose(type, p);
                                last_pose = now;
                                n_pose++;
                                if (hs_active) {
                                    hs_active = false;
                                    Log("picodp: poses recibidas, tracking activo");
                                }
                            }
                        } else if (type == 3) {
                            std::lock_guard<std::mutex> lk(mu_);
                            bool first = !have_offsets_;
                            memcpy(offsets_, P + 4, sizeof(offsets_));
                            have_offsets_ = true;
                            if (first)
                                Log("picodp: offsets opticos del visor: %.4f %.4f %.4f %.4f | %.4f %.4f %.4f %.4f | %.4f %.4f %.4f %.4f",
                                    offsets_[0], offsets_[1], offsets_[2], offsets_[3], offsets_[4], offsets_[5],
                                    offsets_[6], offsets_[7], offsets_[8], offsets_[9], offsets_[10], offsets_[11]);
                        } else if (type == 4 && hs_active) {
                            int total = (P[2] << 8) | P[3], start = (P[4] << 8) | P[5];
                            if (total > 0 && total < 256) {
                                chap_total = total;
                                for (int k = start; k < start + 7 && k < total; k++) chap_seen[k] = true;
                                bool all = true;
                                for (int k = 0; k < total; k++) all &= chap_seen[k];
                                if (all) {
                                    Log("picodp: chaperone completo (%d puntos) -> request sensor", total);
                                    Cmd({0x00, 0x01});
                                    memset(chap_seen, 0, sizeof(chap_seen));
                                    hs_started = now;  // espera poses
                                }
                            }
                        }
                    }
                }
                // sin poses: (re)arrancar el stream
                bool stale = now - (last_pose > 0 ? last_pose : opened) > 1.0;
                if (stale && (!hs_active || now - hs_started > 3.0)) {
                    if (hs_active) {
                        Log("picodp: sin poses tras el handshake (chaperone %d) -> request sensor y reintento",
                            chap_total);
                        Cmd({0x00, 0x01});
                    }
                    Log("picodp: handshake: frecuencia %s Hz + peticion chaperone", rate == 0x5A ? "90" : "72");
                    Cmd({0x64, 0x64, 0x72, 0x72, (uint8_t)rate});
                    Cmd({0x00, 0x00});
                    hs_active = true;
                    hs_started = now;
                }
                if (now - last_stat > 30) {
                    Log("picodp: %.0f poses/s (3 dispositivos)", n_pose / (now - last_stat));
                    n_pose = 0;
                    last_stat = now;
                }
            }
            Log("picodp: HID cerrado (%s); reintentando", path.c_str());
            CloseFd();
            usleep(500000);
        }
    }

    std::atomic<bool> running_{false};
    pthread_t thread_{};
    bool started_ = false;
    std::mutex mu_, wmu_;
    int fd_ = -1;
    PicoPose pose_[3];
    float offsets_[12] = {};
    bool have_offsets_ = false;
    std::atomic<double> last_any_{0};
};

PicoHid g_hid;

DriverPose_t MakePose(const PicoPose &p, bool valid, bool use_vel, const HmdQuaternion_t &head_rot,
                      const double head_off[3]) {
    DriverPose_t d = {};
    d.qWorldFromDriverRotation.w = 1;
    d.qDriverFromHeadRotation = head_rot;
    for (int k = 0; k < 3; k++) d.vecDriverFromHeadTranslation[k] = head_off[k];
    d.qRotation.x = p.q[0];
    d.qRotation.y = p.q[1];
    d.qRotation.z = p.q[2];
    d.qRotation.w = p.q[3];
    for (int k = 0; k < 3; k++) {
        d.vecPosition[k] = p.pos[k];
        d.vecVelocity[k] = use_vel ? p.vel[k] : 0;
        d.vecAngularVelocity[k] = use_vel ? p.angvel[k] : 0;
    }
    d.poseIsValid = valid;
    d.result = valid ? TrackingResult_Running_OK : TrackingResult_Running_OutOfRange;
    d.deviceIsConnected = p.t > 0;
    return d;
}

// ------------------------------------------------------------------ HMD
class PicoHmd : public ITrackedDeviceServerDriver, public IVRDisplayComponent {
public:
    PicoHmd() { LoadSettings(); }

    void LoadSettings() {
        panel_w_ = GetI("panel_width", 1920);
        panel_h_ = GetI("panel_height", 3664);
        rotation_ = GetI("rotation", 90);
        left_on_top_ = GetB("left_eye_on_top", false);  // driver_pico.dll con SteamVR >= 1.21.8: ojo derecho arriba
        pico_model_ = GetB("pico_distortion", true);
        mirror_ = GetB("mirror", false);
        tan_out_ = GetF("tan_outer", 1.07f);
        tan_in_ = GetF("tan_inner", 1.07f);
        tan_up_ = GetF("tan_up", 1.07f);
        tan_down_ = GetF("tan_down", 1.07f);
        k1_ = GetF("k1", 0.22f);
        k2_ = GetF("k2", 0.10f);
        scale_ = GetF("distortion_scale", 1.0f);
        chroma_r_ = GetF("chroma_red", -0.006f);
        chroma_b_ = GetF("chroma_blue", 0.014f);
        lens_cx_ = GetF("lens_center_x", 0.5f);
        lens_cy_ = GetF("lens_center_y", 0.5f);
        ipd_ = GetF("ipd", 0.063f);
        hz_ = (float)GetI("refresh_rate", 72);
        rt_scale_ = GetF("render_scale", 1.0f);
        use_vel_ = GetB("use_velocity", true);
    }

    EVRInitError Activate(uint32_t id) override {
        id_ = id;
        PropertyContainerHandle_t c = VRProperties()->TrackedDeviceToPropertyContainer(id);
        auto *P = VRProperties();
        P->SetStringProperty(c, Prop_ModelNumber_String, "PICO Neo3 Link (DP)");
        P->SetStringProperty(c, Prop_ManufacturerName_String, "PICO");
        P->SetStringProperty(c, Prop_TrackingSystemName_String, "picodp");
        P->SetStringProperty(c, Prop_RenderModelName_String, "generic_hmd");
        P->SetFloatProperty(c, Prop_UserIpdMeters_Float, ipd_);
        P->SetFloatProperty(c, Prop_UserHeadToEyeDepthMeters_Float, 0.f);
        P->SetFloatProperty(c, Prop_DisplayFrequency_Float, hz_);
        P->SetFloatProperty(c, Prop_SecondsFromVsyncToPhotons_Float, GetF("vsync_to_photons", 0.011f));
        P->SetInt32Property(c, Prop_EdidVendorID_Int32, GetI("edid_vendor_id", 0x3241));  // "PIR"
        P->SetInt32Property(c, Prop_EdidProductID_Int32, GetI("edid_product_id", 0x0008));
        P->SetBoolProperty(c, Prop_IsOnDesktop_Bool, false);
        P->SetBoolProperty(c, Prop_DisplayDebugMode_Bool, false);
        P->SetBoolProperty(c, Prop_HasDisplayComponent_Bool, true);
        P->SetBoolProperty(c, Prop_HasCameraComponent_Bool, false);
        P->SetBoolProperty(c, Prop_HasDriverDirectModeComponent_Bool, false);
        P->SetBoolProperty(c, Prop_HasVirtualDisplayComponent_Bool, false);
        P->SetStringProperty(c, Prop_InputProfilePath_String, "{picodp}/input/picodp_hmd_profile.json");
        HmdMatrix34_t l = {}, r = {};
        for (int i = 0; i < 3; i++) l.m[i][i] = r.m[i][i] = 1;
        l.m[0][3] = -ipd_ / 2;
        r.m[0][3] = ipd_ / 2;
        VRServerDriverHost()->SetDisplayEyeToHead(id_, l, r);
        Log("picodp: HMD activo id=%u panel %dx%d rot=%d izq_arriba=%d fov tan o/i/u/d=%.2f/%.2f/%.2f/%.2f k1=%.3f k2=%.3f",
            id, panel_w_, panel_h_, rotation_, left_on_top_, tan_out_, tan_in_, tan_up_, tan_down_, k1_, k2_);
        return VRInitError_None;
    }
    void Deactivate() override { id_ = k_unTrackedDeviceIndexInvalid; }
    void EnterStandby() override {}
    void *GetComponent(const char *name) override {
        if (!strcmp(name, IVRDisplayComponent_Version)) return static_cast<IVRDisplayComponent *>(this);
        return nullptr;
    }
    void DebugRequest(const char *, char *resp, uint32_t n) override {
        if (n) resp[0] = 0;
    }
    DriverPose_t GetPose() override {
        PicoPose p;
        bool have = g_hid.Get(PicoHid::HMD, p);
        static const HmdQuaternion_t idq = {1, 0, 0, 0};
        static const double zero[3] = {0, 0, 0};
        return MakePose(p, have && Now() - p.t < 0.5, use_vel_, idq, zero);
    }
    void Push(const PicoPose &p) {
        if (id_ == k_unTrackedDeviceIndexInvalid) return;
        static const HmdQuaternion_t idq = {1, 0, 0, 0};
        static const double zero[3] = {0, 0, 0};
        DriverPose_t d = MakePose(p, true, use_vel_, idq, zero);
        VRServerDriverHost()->TrackedDevicePoseUpdated(id_, d, sizeof(d));
    }
    void CheckTimeout() {
        if (id_ == k_unTrackedDeviceIndexInvalid) return;
        PicoPose p;
        if (g_hid.Get(PicoHid::HMD, p) && Now() - p.t > 0.5 && Now() - p.t < 5) {
            DriverPose_t d = GetPose();
            VRServerDriverHost()->TrackedDevicePoseUpdated(id_, d, sizeof(d));
        }
    }
    std::string Serial() const { return "PICO-NEO3-DP"; }

    // ---- IVRDisplayComponent
    void GetWindowBounds(int32_t *x, int32_t *y, uint32_t *w, uint32_t *h) override {
        *x = 0;
        *y = 0;
        *w = panel_w_;
        *h = panel_h_;
    }
    bool IsDisplayOnDesktop() override { return false; }
    bool IsDisplayRealDisplay() override { return true; }
    void GetRecommendedRenderTargetSize(uint32_t *w, uint32_t *h) override {
        // un ojo, en su orientacion natural (el panel va girado 90 grados)
        bool rot = !pico_model_ && (rotation_ == 90 || rotation_ == 270);
        // driver_pico.dll: ancho = W * escala, alto = H/2 * escala (1.5 en Windows)
        uint32_t ew = rot ? panel_h_ / 2 : panel_w_, eh = rot ? panel_w_ : panel_h_ / 2;
        *w = (uint32_t)(ew * rt_scale_);
        *h = (uint32_t)(eh * rt_scale_);
    }
    void GetEyeOutputViewport(EVREye eye, uint32_t *x, uint32_t *y, uint32_t *w, uint32_t *h) override {
        bool top = (eye == Eye_Left) == left_on_top_;
        *x = 0;
        *y = top ? 0 : panel_h_ / 2;
        *w = panel_w_;
        *h = panel_h_ / 2;
    }
    void GetProjectionRaw(EVREye eye, float *l, float *r, float *t, float *b) override {
        if (eye == Eye_Left) {
            *l = -tan_out_;
            *r = tan_in_;
        } else {
            *l = -tan_in_;
            *r = tan_out_;
        }
        *t = -tan_up_;
        *b = tan_down_;
    }
    // (u, v) en el viewport de salida del ojo (coordenadas del panel) -> uv en la textura del ojo
    void PanelToEye(float u, float v, float &ex, float &ey) {
        switch (rotation_) {
            case 90: ex = v; ey = 1 - u; break;
            case 270: ex = 1 - v; ey = u; break;
            case 180: ex = 1 - u; ey = 1 - v; break;
            default: ex = u; ey = v; break;
        }
        if (mirror_) ex = 1 - ex;
    }
    // Modelo de PICO (driver_pico.dll 0x180022600 + polinomio 0x180021b50), transcrito tal cual.
    DistortionCoordinates_t PicoDistortion(EVREye eye, float fU, float fV) {
        static const double G[11] = {1.0, 0.346444, 0.548571, 0.012183, 0.321964, 0.80845,
                                     1.781837, 2.5e-05, 0.725699, 0.739226, 0.752608};
        const float kPanelW = 0.1203624f, kPanelWmm = 120.3624039f, kPanelHmm = 63.07f;  // panel 120.36 x 63.07 mm
        const float kFocal = 0.040326f, kOffScale = 0.969858f, kTan = 1.07f;
        // offsets del visor elegidos por IPD (0.058 / 0.063 / 0.069)
        float off[12] = {0}, a = 0, b = 0, c = 0, d = 0, shift = 0;
        bool have = g_hid.Offsets(off);
        if (have) {
            bool same = true;  // si los 8 ultimos son ~0, el visor solo manda un juego
            for (int k = 4; k < 8; k++) same &= fabsf(off[k]) < 1e-4f;
            int set = ipd_ <= 0.06f ? 0 : (ipd_ > 0.065f ? 2 : 1);
            if (same) set = 0;
            a = off[4 * set]; b = off[4 * set + 1]; c = off[4 * set + 2]; d = off[4 * set + 3];
        }
        if (ipd_ <= 0.06f) shift = 0.04154121f;
        else if (ipd_ > 0.065f) shift = -0.04984945f;
        float aspect = (panel_h_ * 0.5f) / panel_w_;
        float xu = 1.f - fU;
        float yv = 0.5f + aspect * (0.5f - fV);
        if (eye == Eye_Left) {
            xu -= b / kPanelHmm * kOffScale;
            yv += (2.f * a / kPanelWmm - shift) * kOffScale;
        } else {
            yv += (2.f * c / kPanelWmm + shift) * kOffScale;
            xu -= d / kPanelHmm * kOffScale;
        }
        float k = panel_w_ * 0.5f * kPanelW / panel_h_ / kFocal;
        float X = (2.f * yv - 1.f) * k, Y = (1.f - 2.f * xu) * k;
        double t = (double)(X * X + Y * Y), p = 1, g = 0;
        for (double coef : G) { g += coef * p; p *= t; }
        double rt = sqrt(t);
        float sG = (float)g;
        float sR = (float)((0.997106 - 0.007057 * t - 0.007586 * rt) * sG);
        float sB = (float)((1.006197 + 0.01459 * t + 0.01529 * rt) * sG);
        DistortionCoordinates_t o;
        auto ch = [&](float *dst, float s) {
            dst[0] = 0.5f * (X * s / kTan + 1.f);
            dst[1] = 0.5f * (Y * s / kTan + 1.f);
        };
        ch(o.rfRed, sR);
        ch(o.rfGreen, sG);
        ch(o.rfBlue, sB);
        return o;
    }
    DistortionCoordinates_t ComputeDistortion(EVREye eye, float u, float v) override {
        if (pico_model_) return PicoDistortion(eye, u, v);
        float ex, ey;
        PanelToEye(u, v, ex, ey);
        // centro optico: lens_center_x se mide hacia la nariz en el ojo izquierdo; espejo en el derecho
        float cx = eye == Eye_Left ? lens_cx_ : 1 - lens_cx_;
        float cy = lens_cy_;
        bool rot = rotation_ == 90 || rotation_ == 270;
        float eye_w = rot ? panel_h_ / 2.f : panel_w_, eye_h = rot ? panel_w_ : panel_h_ / 2.f;
        float R = (eye_w > eye_h ? eye_w : eye_h) / 2.f;
        float dx = (ex - cx) * eye_w / R, dy = (ey - cy) * eye_h / R;
        float r2 = dx * dx + dy * dy;
        float f = (1 + k1_ * r2 + k2_ * r2 * r2) / scale_;
        DistortionCoordinates_t out;
        auto ch = [&](float *dst, float c) {
            dst[0] = cx + (ex - cx) * f * (1 + c);
            dst[1] = cy + (ey - cy) * f * (1 + c);
        };
        ch(out.rfRed, chroma_r_);
        ch(out.rfGreen, 0);
        ch(out.rfBlue, chroma_b_);
        return out;
    }
    bool ComputeInverseDistortion(HmdVector2_t *, EVREye, uint32_t, float, float) override { return false; }

private:
    TrackedDeviceIndex_t id_ = k_unTrackedDeviceIndexInvalid;
    int panel_w_, panel_h_, rotation_;
    bool left_on_top_, mirror_, use_vel_;
    float tan_out_, tan_in_, tan_up_, tan_down_, k1_, k2_, scale_, chroma_r_, chroma_b_, lens_cx_, lens_cy_;
    float ipd_, hz_, rt_scale_;
    bool pico_model_ = true;
};

// ------------------------------------------------------------------ mandos
class PicoController : public ITrackedDeviceServerDriver {
public:
    explicit PicoController(int hand) : hand_(hand) {
        use_vel_ = GetB("use_velocity", true);
        head_rot_ = QuatFromYawPitchRollDeg(GetF("controller_pitch_deg", 0.f), 0.f, 0.f);
        head_off_[0] = 0;
        head_off_[1] = GetF("controller_offset_y", 0.f);
        head_off_[2] = GetF("controller_offset_z", 0.f);
    }
    bool Left() const { return hand_ == PicoHid::LEFT; }
    std::string Serial() const { return Left() ? "PICO-NEO3-CTRL-L" : "PICO-NEO3-CTRL-R"; }

    EVRInitError Activate(uint32_t id) override {
        id_ = id;
        auto *P = VRProperties();
        PropertyContainerHandle_t c = P->TrackedDeviceToPropertyContainer(id);
        P->SetStringProperty(c, Prop_ModelNumber_String, Left() ? "Pico Neo3 Controller left" : "Pico Neo3 Controller right");
        P->SetStringProperty(c, Prop_ManufacturerName_String, "PICO");
        P->SetStringProperty(c, Prop_TrackingSystemName_String, "picodp");
        P->SetStringProperty(c, Prop_ControllerType_String, "oculus_touch");
        P->SetStringProperty(c, Prop_InputProfilePath_String, "{oculus}/input/touch_profile.json");
        P->SetStringProperty(c, Prop_RenderModelName_String,
                             Left() ? "oculus_quest2_controller_left" : "oculus_quest2_controller_right");
        P->SetInt32Property(c, Prop_ControllerRoleHint_Int32,
                            Left() ? TrackedControllerRole_LeftHand : TrackedControllerRole_RightHand);
        P->SetInt32Property(c, Prop_DeviceClass_Int32, TrackedDeviceClass_Controller);
        auto *I = VRDriverInput();
        I->CreateBooleanComponent(c, "/input/system/click", &h_[SYS]);
        I->CreateBooleanComponent(c, "/input/system/touch", &h_[SYS_T]);
        I->CreateBooleanComponent(c, Left() ? "/input/x/click" : "/input/a/click", &h_[A]);
        I->CreateBooleanComponent(c, Left() ? "/input/x/touch" : "/input/a/touch", &h_[A_T]);
        I->CreateBooleanComponent(c, Left() ? "/input/y/click" : "/input/b/click", &h_[B]);
        I->CreateBooleanComponent(c, Left() ? "/input/y/touch" : "/input/b/touch", &h_[B_T]);
        I->CreateBooleanComponent(c, "/input/joystick/click", &h_[JS]);
        I->CreateBooleanComponent(c, "/input/joystick/touch", &h_[JS_T]);
        I->CreateScalarComponent(c, "/input/joystick/x", &h_[JX], VRScalarType_Absolute, VRScalarUnits_NormalizedTwoSided);
        I->CreateScalarComponent(c, "/input/joystick/y", &h_[JY], VRScalarType_Absolute, VRScalarUnits_NormalizedTwoSided);
        I->CreateScalarComponent(c, "/input/trigger/value", &h_[TRG], VRScalarType_Absolute, VRScalarUnits_NormalizedOneSided);
        I->CreateBooleanComponent(c, "/input/trigger/touch", &h_[TRG_T]);
        I->CreateBooleanComponent(c, "/input/trigger/click", &h_[TRG_C]);
        I->CreateScalarComponent(c, "/input/grip/value", &h_[GRP], VRScalarType_Absolute, VRScalarUnits_NormalizedOneSided);
        I->CreateBooleanComponent(c, "/input/grip/touch", &h_[GRP_T]);
        I->CreateBooleanComponent(c, "/input/grip/click", &h_[GRP_C]);
        I->CreateBooleanComponent(c, "/input/thumbrest/touch", &h_[REST_T]);
        I->CreateHapticComponent(c, "/output/haptic", &haptic_);
        Log("picodp: mando %s activo id=%u", Left() ? "izquierdo" : "derecho", id);
        return VRInitError_None;
    }
    void Deactivate() override { id_ = k_unTrackedDeviceIndexInvalid; }
    void EnterStandby() override {}
    void *GetComponent(const char *) override { return nullptr; }
    void DebugRequest(const char *, char *resp, uint32_t n) override {
        if (n) resp[0] = 0;
    }
    DriverPose_t GetPose() override {
        PicoPose p;
        bool have = g_hid.Get(hand_, p);
        return MakePose(p, have && Now() - p.t < 0.5, use_vel_, head_rot_, head_off_);
    }
    void Push(const PicoPose &p) {
        if (id_ == k_unTrackedDeviceIndexInvalid) return;
        DriverPose_t d = MakePose(p, true, use_vel_, head_rot_, head_off_);
        VRServerDriverHost()->TrackedDevicePoseUpdated(id_, d, sizeof(d));
        UpdateInput(p);
    }
    void CheckTimeout() {
        if (id_ == k_unTrackedDeviceIndexInvalid) return;
        PicoPose p;
        if (g_hid.Get(hand_, p) && Now() - p.t > 0.5 && Now() - p.t < 5) {
            DriverPose_t d = GetPose();
            VRServerDriverHost()->TrackedDevicePoseUpdated(id_, d, sizeof(d));
        }
    }
    VRInputComponentHandle_t Haptic() const { return haptic_; }
    int Hand() const { return hand_; }

private:
    void UpdateInput(const PicoPose &p) {
        // throttle a ~250 Hz ya lo da el visor; las entradas solo se envian si cambian
        if (memcmp(p.e, last_e_, 6) == 0 && have_last_) return;
        memcpy(last_e_, p.e, 6);
        have_last_ = true;
        auto *I = VRDriverInput();
        const uint8_t *e = p.e;
        auto axis = [](uint8_t b) {
            float v = (b - 128) / 127.f;
            if (v > 1) v = 1;
            if (v < -1) v = -1;
            return fabsf(v) < 0.04f ? 0.f : v;
        };
        float jx = axis(e[3]), jy = axis(e[2]);
        float trg = e[4] / 255.f, grp = e[5] / 255.f;
        bool sys = e[0] & 0x30;  // 0x10 home, 0x20 menu
        bool a = e[1] & 0x01, b = e[1] & 0x04, js = e[1] & 0x10;
        I->UpdateBooleanComponent(h_[SYS], sys, 0);
        I->UpdateBooleanComponent(h_[SYS_T], sys, 0);
        I->UpdateBooleanComponent(h_[A], a, 0);
        I->UpdateBooleanComponent(h_[A_T], a, 0);
        I->UpdateBooleanComponent(h_[B], b, 0);
        I->UpdateBooleanComponent(h_[B_T], b, 0);
        I->UpdateBooleanComponent(h_[JS], js, 0);
        I->UpdateBooleanComponent(h_[JS_T], js || jx != 0 || jy != 0, 0);
        I->UpdateScalarComponent(h_[JX], jx, 0);
        I->UpdateScalarComponent(h_[JY], jy, 0);
        I->UpdateScalarComponent(h_[TRG], trg, 0);
        I->UpdateBooleanComponent(h_[TRG_T], trg > 0.02f || (e[1] & 0x40), 0);
        I->UpdateBooleanComponent(h_[TRG_C], trg > 0.9f, 0);
        I->UpdateScalarComponent(h_[GRP], grp, 0);
        I->UpdateBooleanComponent(h_[GRP_T], grp > 0.02f, 0);
        I->UpdateBooleanComponent(h_[GRP_C], (e[0] & 0x01) || grp > 0.9f, 0);
        I->UpdateBooleanComponent(h_[REST_T], false, 0);
    }

    enum { SYS, SYS_T, A, A_T, B, B_T, JS, JS_T, JX, JY, TRG, TRG_T, TRG_C, GRP, GRP_T, GRP_C, REST_T, N_H };
    int hand_;
    TrackedDeviceIndex_t id_ = k_unTrackedDeviceIndexInvalid;
    VRInputComponentHandle_t h_[N_H] = {};
    VRInputComponentHandle_t haptic_ = k_ulInvalidInputComponentHandle;
    uint8_t last_e_[6] = {};
    bool have_last_ = false, use_vel_ = true;
    HmdQuaternion_t head_rot_;
    double head_off_[3];
};

// ------------------------------------------------------------------ proveedor
class PicoProvider : public IServerTrackedDeviceProvider {
public:
    EVRInitError Init(IVRDriverContext *ctx) override {
        VR_INIT_SERVER_DRIVER_CONTEXT(ctx);
        Log("picodp: Init (driver para PICO Neo 3 Link en modo DP)");
        if (GetB("enable", true) == false) return VRInitError_Init_HmdNotFound;
        hmd_ = new PicoHmd();
        ctrl_[0] = new PicoController(PicoHid::LEFT);
        ctrl_[1] = new PicoController(PicoHid::RIGHT);
        g_hid.on_pose = [this](int dev, const PicoPose &p) {
            if (dev == PicoHid::HMD)
                hmd_->Push(p);
            else
                ctrl_[dev - 1]->Push(p);
        };
        g_hid.Start();
        VRServerDriverHost()->TrackedDeviceAdded(hmd_->Serial().c_str(), TrackedDeviceClass_HMD, hmd_);
        for (auto *c : ctrl_)
            VRServerDriverHost()->TrackedDeviceAdded(c->Serial().c_str(), TrackedDeviceClass_Controller, c);
        return VRInitError_None;
    }
    void Cleanup() override {
        g_hid.Stop();
        g_hid.on_pose = nullptr;
        VR_CLEANUP_SERVER_DRIVER_CONTEXT();
    }
    const char *const *GetInterfaceVersions() override { return k_InterfaceVersions; }
    void RunFrame() override {
        VREvent_t ev;
        while (VRServerDriverHost()->PollNextEvent(&ev, sizeof(ev))) {
            if (ev.eventType != VREvent_Input_HapticVibration) continue;
            for (auto *c : ctrl_) {
                if (c->Haptic() != ev.data.hapticVibration.componentHandle) continue;
                auto &hv = ev.data.hapticVibration;
                if (hv.fAmplitude <= 0) break;
                double now = Now();
                int i = c->Hand() - 1;
                // los juegos mandan un pulso por frame: limitar a uno cada 50 ms por mano
                if (now - last_haptic_[i] < 0.05) break;
                last_haptic_[i] = now;
                g_hid.Vibrate(c->Hand(), hv.fDurationSeconds, 1.0f, hv.fAmplitude);
            }
        }
        hmd_->CheckTimeout();
        for (auto *c : ctrl_) c->CheckTimeout();
    }
    bool ShouldBlockStandbyMode() override { return false; }
    void EnterStandby() override {}
    void LeaveStandby() override {}

private:
    PicoHmd *hmd_ = nullptr;
    PicoController *ctrl_[2] = {nullptr, nullptr};
    double last_haptic_[2] = {0, 0};
};

PicoProvider g_provider;

}  // namespace

extern "C" __attribute__((visibility("default"))) void *HmdDriverFactory(const char *name, int *ret) {
    if (!strcmp(name, IServerTrackedDeviceProvider_Version)) return &g_provider;
    if (ret) *ret = VRInitError_Init_InterfaceNotFound;
    return nullptr;
}
