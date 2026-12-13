import pygame
import serial
import threading
import queue
import time
import random
import argparse
import json
import os
from collections import deque

# --- Parse Command Line Arguments ---
parser = argparse.ArgumentParser(description='GeigerNG Display App - Real-time TRNG visualization')
parser.add_argument('--test-mode', action='store_true',
                    help='Use system RNG instead of serial input for testing')
parser.add_argument('--port', type=str, default='/dev/ttyUSB0',
                    help='Serial port device name (default: /dev/ttyUSB0)')
parser.add_argument('--baud-rate', type=int, default=115200,
                    help='Serial communication baud rate (default: 115200)')
parser.add_argument('--width', type=int, default=1480,
                    help='Screen width in pixels (default: 1480)')
parser.add_argument('--height', type=int, default=320,
                    help='Screen height in pixels (default: 320)')
parser.add_argument('--min-speed', type=int, default=50,
                    help='Minimum scroll speed in pixels/sec (default: 50)')
parser.add_argument('--max-speed', type=int, default=300,
                    help='Maximum scroll speed in pixels/sec (default: 300)')
parser.add_argument('--font-size', type=int, default=36,
                    help='Font size for the digits (default: 36)')
parser.add_argument('--windowed', action='store_true',
                    help='Run in windowed mode instead of fullscreen')
parser.add_argument('--mqtt-host', type=str, default=None,
                    help='MQTT broker host. Enables the random number service when set')
parser.add_argument('--mqtt-port', type=int, default=1883,
                    help='MQTT broker port (default: 1883)')
parser.add_argument('--mqtt-user', type=str, default=None,
                    help='MQTT username (password is read from GEIGERNG_MQTT_PASSWORD)')
parser.add_argument('--mqtt-request-topic', type=str, default='trng/request',
                    help='Topic to listen on for requests (default: trng/request)')
parser.add_argument('--mqtt-reply-topic', type=str, default='trng/random',
                    help='Topic to publish random numbers to (default: trng/random)')

args = parser.parse_args()

# Validate arguments
if args.min_speed <= 0:
    parser.error("Minimum speed must be positive")
if args.max_speed <= args.min_speed:
    parser.error("Maximum speed must be greater than minimum speed")
if args.width <= 0 or args.height <= 0:
    parser.error("Screen dimensions must be positive")
if args.baud_rate <= 0:
    parser.error("Baud rate must be positive")
if args.font_size <= 0:
    parser.error("Font size must be positive")

# --- Configuration Constants ---
PORT = args.port                # Serial port device name
BAUD_RATE = args.baud_rate      # Baud rate for serial communication
SCREEN_WIDTH = args.width       # Width of the window
SCREEN_HEIGHT = args.height     # Height of the window
FONT_SIZE = args.font_size      # Font size for the digits
FG_COLOR = (0, 255, 0)          # Text color: green (R,G,B)
BG_COLOR = (0, 0, 0)            # Background color: black
MAX_SCROLL_SPEED = args.max_speed  # Max scroll speed in pixels/sec (upper bound)
MIN_SCROLL_SPEED = args.min_speed  # Min scroll speed in pixels/sec (lower bound)
SCANLINE_SPACING = 4            # Pixel spacing between scanlines (for CRT effect)
SCANLINE_ALPHA = 60             # Alpha value for scanlines (0-255, 255=opaque)
FLICKER_PROBABILITY = 0.9       # Probability (0-1) of a flicker each frame
FLICKER_ALPHA = 20              # Alpha for flicker overlay (small value for subtle effect)
TEST_MODE = args.test_mode      # Whether to use simulated data
ENTROPY_POOL_BITS = 4096        # Bits kept for the MQTT service (oldest dropped when full)
MQTT_MAX_BYTES = 8              # Largest number a single request can ask for
MQTT_REPLY_DELAY = 0.15         # Seconds to wait before replying (lets the requester start listening)

# --- Global variables for thread communication ---
serial_queue = queue.Queue()   # Thread-safe queue for incoming characters
stop_event = threading.Event() # Event to signal the serial thread to stop
entropy_pool = deque(maxlen=ENTROPY_POOL_BITS)  # Bits waiting to be handed out over MQTT
entropy_lock = threading.Lock()                 # Guards entropy_pool

def take_entropy(num_bits):
    """Remove num_bits from the pool and return them as an int, or None if the pool is short.

    Bits are consumed, so no bit is ever handed out twice.
    """
    with entropy_lock:
        if len(entropy_pool) < num_bits:
            return None
        value = 0
        for _ in range(num_bits):
            value = (value << 1) | entropy_pool.popleft()
        return value

def entropy_available():
    """Number of unused bits currently in the pool."""
    with entropy_lock:
        return len(entropy_pool)

def handle_entropy_request(payload):
    """Build the reply (a dict) for one MQTT request payload."""
    try:
        num_bytes = int(json.loads(payload or b'{}').get('bytes', 4))
    except (ValueError, TypeError, AttributeError):
        num_bytes = 4
    num_bytes = max(1, min(num_bytes, MQTT_MAX_BYTES))
    value = take_entropy(num_bytes * 8)
    if value is None:
        return {'error': 'insufficient_entropy',
                'available_bits': entropy_available(),
                'requested_bits': num_bytes * 8}
    return {'value': value, 'bytes': num_bytes,
            'source': 'test' if TEST_MODE else 'geiger'}

def start_mqtt():
    """Connect to the broker and answer random number requests in a background thread."""
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        print("MQTT disabled: paho-mqtt is not installed (uv sync --extra mqtt)")
        return None

    def on_connect(client, userdata, flags, reason_code, properties):
        print(f"MQTT connected ({reason_code}), listening on {args.mqtt_request_topic}")
        client.subscribe(args.mqtt_request_topic)

    def on_request(client, userdata, msg):
        reply = handle_entropy_request(msg.payload)
        time.sleep(MQTT_REPLY_DELAY)
        client.publish(args.mqtt_reply_topic, json.dumps(reply))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='geigerng-app')
    if args.mqtt_user:
        client.username_pw_set(args.mqtt_user, os.environ.get('GEIGERNG_MQTT_PASSWORD'))
    client.on_connect = on_connect
    client.message_callback_add(args.mqtt_request_topic, on_request)
    # connect_async + loop_start retries in the background, so a broker that is
    # down or unreachable never blocks or crashes the display.
    client.connect_async(args.mqtt_host, args.mqtt_port)
    client.loop_start()
    return client

# --- Serial Reader Thread Function ---
def read_serial():
    """Background thread: continuously read from serial and enqueue the data."""
    if TEST_MODE:
        # Simulate data with system RNG for testing
        print("Running in test mode - using system RNG for data simulation")
        while not stop_event.is_set():
            # Generate random 0 or 1
            char = str(random.randint(0, 1))
            serial_queue.put(char)
            with entropy_lock:
                entropy_pool.append(int(char))
            # Add some delay to simulate realistic data rate (adjustable)
            time.sleep(0.01)  # 100 Hz rate
        return

    # Normal serial mode
    try:
        ser = serial.Serial(PORT, BAUD_RATE, timeout=0.1)
        print(f"Connected to serial port {PORT} at {BAUD_RATE} baud")
    except serial.SerialException as e:
        print(f"Serial error: {e}")
        return  # Cannot open port, exit thread

    # Continuously read from serial until stop_event is set
    while not stop_event.is_set():
        try:
            byte = ser.read(1)  # read one byte (returns bytes object of length 0 or 1)
        except serial.SerialException as e:
            print(f"Serial read error: {e}")
            break
        if byte:
            # Decode to text and filter only '0' or '1'
            try:
                char = byte.decode('ascii')
            except UnicodeDecodeError:
                continue  # ignore non-ASCII bytes
            if char == '0' or char == '1':
                serial_queue.put(char)
                with entropy_lock:
                    entropy_pool.append(int(char))
    ser.close()

# Start the serial reader thread as a daemon
serial_thread = threading.Thread(target=read_serial, daemon=True)
serial_thread.start()

# Start the optional MQTT random number service
mqtt_client = start_mqtt() if args.mqtt_host else None

# --- Pygame Setup ---
pygame.init()
display_flags = pygame.SCALED
if not args.windowed:
    display_flags |= pygame.FULLSCREEN
screen = pygame.display.set_mode((SCREEN_WIDTH, SCREEN_HEIGHT), display_flags)
pygame.display.set_caption("GeigerNG Display App")
# Fill background initially
screen.fill(BG_COLOR)
pygame.display.flip()

print(f"Display: {SCREEN_WIDTH}x{SCREEN_HEIGHT} {'(fullscreen)' if not args.windowed else '(windowed)'}")
print(f"Scroll speed range: {MIN_SCROLL_SPEED}-{MAX_SCROLL_SPEED} pixels/sec")

# Font setup: use a monospace font for consistent character width
font = pygame.font.SysFont("monospace", FONT_SIZE, bold=True)
# Pre-render digit surfaces for '0' and '1'
digit_surface = {
    '0': font.render('0', True, FG_COLOR),
    '1': font.render('1', True, FG_COLOR)
}
char_width = digit_surface['0'].get_width()  # width of one character
char_height = digit_surface['0'].get_height()
# Vertical position to draw text (centered vertically in the window)
text_y = (SCREEN_HEIGHT - char_height) // 2

# Prepare scanline overlay surface (we can create once and reuse)
scanline_surface = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.SRCALPHA)
scanline_surface.fill((0, 0, 0, 0))  # start fully transparent
# Draw horizontal lines with the specified alpha
for y in range(0, SCREEN_HEIGHT, SCANLINE_SPACING):
    pygame.draw.line(scanline_surface, (0, 0, 0, SCANLINE_ALPHA), (0, y), (SCREEN_WIDTH, y))

# Buffer (deque) for characters currently on screen or waiting to scroll in
display_buffer = deque()  # buffer to hold characters (no maxlen, we'll manage it manually)
MAX_BUFFER_SIZE = 1000    # maximum number of characters to keep in buffer

# Variables for scrolling
scroll_x = 0.0      # horizontal offset for the leftmost character
speed = MIN_SCROLL_SPEED  # current scroll speed in pixels/sec
last_speed_update = time.time()
chars_received = 0   # counter for characters in the current timing window

# --- Main Loop ---
clock = pygame.time.Clock()
running = True
while running:
    # Event handling
    for event in pygame.event.get():
        if event.type == pygame.QUIT:
            running = False
        elif event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                running = False

    # Get all new serial characters from the queue
    while not serial_queue.empty():
        ch = serial_queue.get_nowait()

        # If buffer is already at max size, drop this character without processing
        if len(display_buffer) >= MAX_BUFFER_SIZE:
            continue  # Skip this character - don't add to buffer or count it

        # If adding first character to an empty buffer, reset scroll position to screen width
        if len(display_buffer) == 0:
            scroll_x = float(SCREEN_WIDTH)

        # Append the corresponding surface to the display buffer
        display_buffer.append(digit_surface[ch])
        chars_received += 1  # count it for rate calculation (only characters actually displayed)

    # Calculate time since last speed update and update speed if 1 second passed
    current_time = time.time()
    if current_time - last_speed_update >= 1.0:
        # Compute incoming rate (chars per second) over the last interval
        rate = chars_received / (current_time - last_speed_update)
        # Adjust scroll speed proportional to rate, within bounds
        target_speed = char_width * rate
        if target_speed > MAX_SCROLL_SPEED:
            target_speed = MAX_SCROLL_SPEED
        if target_speed < MIN_SCROLL_SPEED:
            target_speed = MIN_SCROLL_SPEED
        speed = target_speed
        # Reset counters for next interval
        chars_received = 0
        last_speed_update = current_time

    # Scroll the text by moving the offset
    # Calculate movement for this frame (speed * frame_time)
    dt = clock.get_time() / 1000.0  # delta time in seconds from last frame
    scroll_x -= speed * dt

    # Remove characters that have completely scrolled off screen (to the left)
    # If the leftmost char is off to the left beyond its width, drop it
    while display_buffer and scroll_x <= -char_width:
        display_buffer.popleft()
        scroll_x += char_width  # adjust offset forward when removing leftmost

    # Clear screen
    screen.fill(BG_COLOR)

    # Draw all characters in the buffer at their calculated positions
    # The i-th character in deque is at x = scroll_x + i * char_width
    for i, surf in enumerate(display_buffer):
        x = scroll_x + i * char_width
        screen.blit(surf, (x, text_y))

    # Apply CRT scanline effect (overlay horizontal lines)
    screen.blit(scanline_surface, (0, 0))

    # Apply glow effect: downscale and upscale the screen to blur
    # First, copy the current screen (with text and scanlines) for processing
    frame_surface = screen.copy()
    # Scale down the surface to half resolution
    small_size = (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2)
    small_surface = pygame.transform.smoothscale(frame_surface, small_size)
    # Scale it back up to original size
    blurred_surface = pygame.transform.smoothscale(small_surface, (SCREEN_WIDTH, SCREEN_HEIGHT))
    # Set an alpha for the blurred surface and blit it on top to create a glow
    blurred_surface.set_alpha(100)  # around 40% opacity
    screen.blit(blurred_surface, (0, 0))

    # Apply flicker effect: occasionally flash a very slight overlay
    if FLICKER_PROBABILITY > 0:
        if random.random() < FLICKER_PROBABILITY:  # random chance
            flicker_overlay = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.SRCALPHA)
            # Fill with nearly transparent white to lighten the screen slightly
            flicker_overlay.fill((255, 255, 255, FLICKER_ALPHA))
            screen.blit(flicker_overlay, (0, 0))

    # Update the display
    pygame.display.flip()

    # Cap the frame rate (e.g., 60 FPS)
    clock.tick(60)

# --- Cleanup on Exit ---
stop_event.set()       # signal the serial thread to stop
if mqtt_client is not None:
    mqtt_client.loop_stop()
    mqtt_client.disconnect()
pygame.quit()
