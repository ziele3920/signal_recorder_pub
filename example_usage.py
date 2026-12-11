"""
Example usage of RecordingOrchestrator - Simplified high-level API.

This demonstrates the orchestrator which provides a single entry point
for managing the entire recording system lifecycle.
"""

import asyncio

from src.backend.recording_orchestrator import RecordingOrchestrator, SystemState
from src.backend.plugins_manager import PluginsManager


async def simple_orchestrator_example(simulator=False):
    """Simple example using the orchestrator."""
    print("\n" + "=" * 60)
    print("Recording Orchestrator - Simple Example")
    print("=" * 60)
    
    # Load device plugin
    plugins_manager = PluginsManager()
    plugins = plugins_manager.get_available_device_plugins()
    
    if not plugins:
        print("No device plugins found.")
        return
    
    if simulator:
        selected_plugin = plugins[2]
    else:
        selected_plugin = plugins[0]
    device = plugins_manager.load_device_plugin(
        selected_plugin["directory_name"],
        class_name=selected_plugin["class_name"]
    )
    
    if not device:
        print("Failed to load device plugin.")
        return
    
    # Create orchestrator
    orchestrator = RecordingOrchestrator(
        output_dir="./recordings",
        health_check_interval_s=3.0
    )
    
    # Setup callbacks (optional)
    def on_state_change(state: SystemState):
        print(f"[STATE] → {state.value}")
    
    def on_error(message: str):
        print(f"[ERROR] {message}")
    
    def on_progress(message: str, details: dict):
        print(f"[PROGRESS] {message}")
    
    orchestrator.set_callbacks(
        on_state_change=on_state_change,
        on_error=on_error,
        on_progress=on_progress
    )
    
    try:
        # Step 1: Add device
        print("\n1. Adding device...")
        orchestrator.add_device(device)
        
        # Step 2: Connect
        print("\n2. Connecting...")
        if not await orchestrator.connect_all():
            print("Connection failed!")
            return
        
        # Step 3: Start recording (also starts reading and health monitoring)
        print("\n3. Starting recording...")
        if not await orchestrator.start_recording():
            print("Failed to start recording!")
            await orchestrator.disconnect_all()
            return
        
        # Step 4: Record for 10 seconds
        print("\n4. Recording for 10 seconds...")
        for i in range(10):
            await asyncio.sleep(1)
            stats = orchestrator.get_recording_stats()
            health = orchestrator.get_health_status()
            
            health_str = "✓" if all(health.values()) else "✗"
            print(f"   Recording... {stats['duration_seconds']:.1f}s {health_str}")
        
        # Step 5: Stop recording (also stops reading and health monitoring)
        print("\n5. Stopping recording...")
        await orchestrator.stop_recording()
        
        # Step 6: Disconnect
        print("\n6. Disconnecting...")
        await orchestrator.disconnect_all()
        
        print("\n✓ Recording completed successfully!")
        
    except KeyboardInterrupt:
        print("\n\nInterrupted! Shutting down...")
        await orchestrator.shutdown()
    except Exception as e:
        print(f"\nError: {e}")
        await orchestrator.shutdown()


async def orchestrator_with_callbacks_example():
    """Example with detailed callback handling."""
    print("\n" + "=" * 60)
    print("Recording Orchestrator - Callbacks Example")
    print("=" * 60)
    
    # Load device plugin
    plugins_manager = PluginsManager()
    plugins = plugins_manager.get_available_device_plugins()
    
    if not plugins:
        print("No device plugins found.")
        return
    
    selected_plugin = plugins[0]
    device = plugins_manager.load_device_plugin(
        selected_plugin["directory_name"],
        class_name=selected_plugin["class_name"]
    )
    
    if not device:
        print("Failed to load device plugin.")
        return
    
    # Create orchestrator
    orchestrator = RecordingOrchestrator(
        output_dir="./recordings",
        health_check_interval_s=2.0
    )
    
    # Setup detailed callbacks
    def on_state_change(state: SystemState):
        print(f"\n🔄 State changed to: {state.value.upper()}")
    
    def on_error(message: str):
        print(f"\n❌ Error: {message}")
    
    def on_progress(message: str, details: dict):
        print(f"\n✅ {message}")
        if details:
            print(f"   Details: {details}")
    
    def on_device_stalled(device_name: str, stream_name: str):
        print(f"\n🚨 ALERT: {device_name}/{stream_name} stopped receiving data!")

    def on_device_recovered(device_name: str, stream_name: str):
        print(f"\n💚 {device_name}/{stream_name} is back online!")
    
    orchestrator.set_callbacks(
        on_state_change=on_state_change,
        on_error=on_error,
        on_progress=on_progress,
        on_device_stalled=on_device_stalled,
        on_device_recovered=on_device_recovered
    )
    
    try:
        # Pipeline: add → connect → record → stop → disconnect
        orchestrator.add_device(device)
        
        if not await orchestrator.connect_all():
            return
        
        if not await orchestrator.start_recording():
            await orchestrator.shutdown()
            return
        
        # Monitor for 15 seconds
        print("\nMonitoring recording (15 seconds)...")
        for i in range(15):
            await asyncio.sleep(1)
            
            # Print status every 3 seconds
            if (i + 1) % 3 == 0:
                print(f"\n--- Status at {i+1}s ---")
                orchestrator.print_status_report()
        
        await orchestrator.stop_recording()
        await orchestrator.disconnect_all()
        
        print("\n✓ Recording session completed!")
        
    except KeyboardInterrupt:
        print("\n\n⏸  Interrupted! Performing graceful shutdown...")
        await orchestrator.shutdown()
        print("Shutdown complete.")


async def orchestrator_error_handling_example():
    """Example demonstrating error handling and recovery."""
    print("\n" + "=" * 60)
    print("Recording Orchestrator - Error Handling Example")
    print("=" * 60)
    
    orchestrator = RecordingOrchestrator()
    
    # Try invalid operations to show error handling
    print("\n1. Trying to connect without devices:")
    result = await orchestrator.connect_all()
    print(f"   Result: {result}")
    
    print("\n2. Trying to start recording while not connected:")
    result = await orchestrator.start_recording()
    print(f"   Result: {result}")
    
    print("\n3. Trying to stop recording while not recording:")
    result = await orchestrator.stop_recording()
    print(f"   Result: {result}")
    
    # Now do it correctly
    plugins_manager = PluginsManager()
    plugins = plugins_manager.get_available_device_plugins()
    
    if plugins:
        device = plugins_manager.load_device_plugin(
            plugins[0]["directory_name"],
            class_name=plugins[0]["class_name"]
        )
        
        if device:
            print("\n4. Correct workflow:")
            orchestrator.add_device(device)
            
            if await orchestrator.connect_all():
                print("   ✓ Connected")
                
                if await orchestrator.start_recording():
                    print("   ✓ Recording started")
                    await asyncio.sleep(3)
                    
                    await orchestrator.stop_recording()
                    print("   ✓ Recording stopped")
                
                await orchestrator.disconnect_all()
                print("   ✓ Disconnected")


async def sdk_device_example():
    """Example using SDK-based device with calibration."""
    print("\n" + "=" * 60)
    print("Recording Orchestrator - SDK Device with Calibration")
    print("=" * 60)
    
    # Load SDK device plugin
    plugins_manager = PluginsManager()
    plugins = plugins_manager.get_available_device_plugins()
    
    # Find SDK device
    spectrumc23_sdk_plugin = None
    for plugin in plugins:
        if plugin["class_name"] == "SpectrumC23Sdk":
            spectrumc23_sdk_plugin = plugin
            break
    
    if not spectrumc23_sdk_plugin:
        print("SpectrumC23Sdk plugin not found.")
        print("Available plugins:", [p["class_name"] for p in plugins])
        return
    
    # Load SpectrumC23Sdk plugin
    device = plugins_manager.load_device_plugin(
        spectrumc23_sdk_plugin["directory_name"],
        class_name=spectrumc23_sdk_plugin["class_name"]
    )
    
    if not device:
        print("Failed to load SpectrumC23Sdk plugin.")
        return
    
    # Configure device (in real usage, these would be parameters)
    # You can modify these paths/settings as needed
    device.api_host = "localhost"
    device.api_port = 9600
    device.template_path = "./assets/plugins/devices/spectrum_c23/example_template_new.template"
    device.calibration_timeout = 120
    
    print(f"\nDevice configuration:")
    print(f"  API: {device.api_host}:{device.api_port}")
    print(f"  Template: {device.template_path}")
    print(f"  Requires calibration: {device.requires_calibration}")
    
    # Create orchestrator
    orchestrator = RecordingOrchestrator(
        output_dir="./recordings",
        health_check_interval_s=3.0
    )
    
    # Setup callbacks
    def on_state_change(state: SystemState):
        print(f"[STATE] → {state.value.upper()}")
    
    def on_error(message: str):
        print(f"[ERROR] {message}")
    
    def on_progress(message: str, details: dict):
        print(f"[PROGRESS] {message}")
    
    orchestrator.set_callbacks(
        on_state_change=on_state_change,
        on_error=on_error,
        on_progress=on_progress
    )
    
    try:
        # Step 1: Add device
        print("\n1. Adding SDK device...")
        orchestrator.add_device(device)
        
        # Step 2: Connect (this will also trigger calibration)
        print("\n2. Connecting and calibrating...")
        print("   Note: Calibration may take up to 2 minutes")
        if not await orchestrator.connect_all():
            print("Connection/calibration failed!")
            return
        
        print("\n   ✓ Device connected and calibrated")
        
        # Step 3: Start recording
        print("\n3. Starting recording...")
        if not await orchestrator.start_recording():
            print("Failed to start recording!")
            await orchestrator.disconnect_all()
            return
        
        # Step 4: Record for 15 seconds
        print("\n4. Recording for 15 seconds...")
        for i in range(15):
            await asyncio.sleep(1)
            stats = orchestrator.get_recording_stats()
            health = orchestrator.get_health_status()
            
            health_str = "✓" if all(health.values()) else "✗"
            print(f"   Recording... {stats['duration_seconds']:.1f}s {health_str}")
        
        # Step 5: Stop recording
        print("\n5. Stopping recording...")
        await orchestrator.stop_recording()
        
        # Step 6: Disconnect
        print("\n6. Disconnecting...")
        await orchestrator.disconnect_all()
        
        print("\n✓ SDK device recording completed successfully!")
        
    except KeyboardInterrupt:
        print("\n\nInterrupted! Shutting down...")
        await orchestrator.shutdown()
    except Exception as e:
        print(f"\nError: {e}")
        import traceback
        traceback.print_exc()
        await orchestrator.shutdown()


if __name__ == "__main__":
    print("\nSelect example:")
    print("1. Simple orchestrator example")
    print("2. Orchestrator with status callbacks")
    print("3. Error handling example")
    print("4. SDK device with calibration")
    print("5. Run simple orchestrator with simulator plugin")
    
    choice = input("\nEnter choice (1-5, default=1): ").strip() or "1"
    
    try:
        if choice == "1":
            asyncio.run(simple_orchestrator_example(simulator=False))
        elif choice == "2":
            asyncio.run(orchestrator_with_callbacks_example())
        elif choice == "3":
            asyncio.run(orchestrator_error_handling_example())
        elif choice == "4":
            asyncio.run(sdk_device_example())
        elif choice == "5":
            asyncio.run(simple_orchestrator_example(simulator=True))
        else:
            print("Invalid choice, running simple example...")
            asyncio.run(simple_orchestrator_example())
    except KeyboardInterrupt:
        print("\n\nExiting...")
